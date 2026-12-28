#!/usr/bin/env python3
"""
SelfMediaWorkbench · 多平台 5 层诊断分析引擎与台账刷新器
- 读取 snapshots/YYYY-MM-DD.json + 历史快照 + video_registry.json
- 自动绑定/新增母视频三端主键映射
- 计算 5 层诊断指标：
  0) 风控与分发准入闸门
  1) 入口双战（小红书双列首页 vs 单列视频流；视频号 0→3s；抖音 2s 跳出与不感兴趣）
  2) 相对同类基准 Δ 留存曲线 & 最大流失秒定位 & 小红书 5 维诊断
  3) 分平台价值指标（含视频号广义社交扩散率=(转发+小红心)/播放 & 来源验证）+ 跨端四象限
  4) 商单人群纯度体检 + 账号漏斗（主页访客×转粉率、活跃铁粉、24h 黄金时段）
- 精准刷新 实验批台账.md（保留老板手写预测、AI裁判、评论矿池与人工结论，附加机器深度诊断块）
- 打印简洁清晰的《今日开工数据简报》
"""

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import metrics_store


@contextlib.contextmanager
def registry_lock(reg_path: Path):
    lock_path = reg_path.parent / ".video_registry.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def save_registry_atomic(reg_path: Path, registry: Dict[str, Any]) -> None:
    tmp = reg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(reg_path)


TIER1_CITIES = {"北京", "上海", "深圳", "广州", "杭州", "海外"}
CORE_INTERESTS = {"科技数码", "职场", "教育", "互联网", "财经", "数码", "科学科普"}


def safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None or val == "" or val == "-" or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        f = float(val)
        return f if f == f and f not in (float("inf"), float("-inf")) else default
    s = str(val).strip().replace("%", "").replace("秒", "").replace("s", "").replace(",", "").replace("+", "")
    mul = 1.0
    if s.endswith(("万", "w", "W")):
        mul = 10000.0
        s = s[:-1].strip()
    elif s.endswith(("千", "k", "K")):
        mul = 1000.0
        s = s[:-1].strip()
    try:
        f = float(s) * mul
        return f if f == f and f not in (float("inf"), float("-inf")) else default
    except Exception:
        return default


def safe_int(val: Any, default: int = 0) -> int:
    f = safe_float(val, None)
    return int(round(f)) if f is not None else default


def ts_to_date(ts: Any) -> str:
    v = safe_float(ts, None)
    if not v:
        return ""
    if v > 1e12:
        v = v / 1000.0
    try:
        return datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d")
    except Exception:
        return ""


def ts_to_dt(ts: Any) -> Optional[datetime.datetime]:
    v = safe_float(ts, None)
    if not v:
        return None
    if v > 1e12:
        v = v / 1000.0
    try:
        return datetime.datetime.fromtimestamp(v)
    except Exception:
        return None


def norm_title(s: str) -> str:
    s = re.sub(r"#\S+", "", s or "")
    s = re.sub(r"[\s\W_]+", "", s)
    return s.lower()


def title_match_score(a: str, b: str) -> float:
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    if na[:6] and na[:6] in nb:
        return 0.95
    if nb[:6] and nb[:6] in na:
        return 0.95
    sa, sb = set(na[:20]), set(nb[:20])
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(1, min(len(sa), len(sb)))


def parse_xhs_diag5(diag5_text: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not diag5_text:
        return out
    for dim, txt in diag5_text.items():
        if not txt:
            continue
        item: Dict[str, Any] = {}
        m_pct = re.search(r"超过\s*([\d.]+)%\s*同类", txt)
        if m_pct:
            item["beat_pct"] = float(m_pct.group(1))
        m_med = re.search(r"同类中位数\s*([\d.]+)(%|秒)?", txt)
        if m_med:
            item["median"] = float(m_med.group(1))
            item["unit"] = m_med.group(2) or ""
        if dim == "流量转化":
            m = re.search(r"封面点击率\s*([\d.]+)%", txt)
            if m:
                item["value"] = float(m.group(1))
        elif dim == "互动表现":
            m = re.search(r"互动率\s*([\d.]+)%", txt)
            if m:
                item["value"] = float(m.group(1))
        elif dim == "视频画质":
            m = re.search(r"画质得分\s*([\d.]+)", txt)
            if m:
                item["value"] = float(m.group(1))
        elif dim == "内容深度":
            m = re.search(r"平均观看时长\s*([\d.]+)秒", txt)
            if m:
                item["value"] = float(m.group(1))
        elif dim == "开头吸引力":
            m = re.search(r"5秒完播率\s*([\d.]+)%", txt)
            if m:
                item["value"] = float(m.group(1))
        out[dim] = item
    return out


def analyze_xhs_trend(trend: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not trend or trend.get("no_data"):
        return {}
    t_map = {int(x["date"]): float(x["count"]) for x in (trend.get("trend_list") or []) if "date" in x and "count" in x}
    s_map = {int(x["date"]): float(x["count"]) for x in (trend.get("similar_trend_list") or []) if "date" in x and "count" in x}
    if not t_map:
        return {}
    secs = sorted(t_map.keys())
    max_sec = secs[-1]
    deltas = {}
    for sec in (1, 2, 5, max_sec):
        if sec in t_map and sec in s_map:
            deltas[str(sec)] = {
                "mine": t_map[sec],
                "similar": s_map[sec],
                "delta": round(t_map[sec] - s_map[sec], 1),
            }
    # 找最大单秒跌落点
    max_drop = 0.0
    max_drop_span = ""
    for i in range(1, len(secs)):
        prev_s, cur_s = secs[i - 1], secs[i]
        drop = t_map[prev_s] - t_map[cur_s]
        if drop > max_drop:
            max_drop = drop
            max_drop_span = f"{prev_s}s→{cur_s}s"
    # 定性
    d2 = deltas.get("2", {}).get("delta")
    d5 = deltas.get("5", {}).get("delta")
    verdict = "数据不足"
    if d2 is not None and d5 is not None:
        if d2 >= -2 and d5 >= 0:
            verdict = "全程跑赢或打平同类"
        elif d2 >= -5 and d5 < -10:
            verdict = "开头尚可、中段掉队"
        elif d2 <= -15 and d5 <= -20:
            verdict = "第2s起明显落后同类"
        else:
            verdict = "略低于同类基准"
    summary_raw = trend.get("summary") or ""
    summary_clean = re.sub(r"<[^>]+>", "", summary_raw)
    m_leave5 = re.search(r"超过\s*(\d+)%", summary_clean)
    return {
        "max_sec": max_sec,
        "deltas": deltas,
        "max_drop_pt": round(max_drop, 1),
        "max_drop_span": max_drop_span,
        "leave_within_5s_pct": int(m_leave5.group(1)) if m_leave5 else None,
        "verdict": verdict,
    }


def analyze_xhs_source(source_obj: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not source_obj or source_obj.get("no_data"):
        return {}
    by_name: Dict[str, Any] = {}
    for s in source_obj.get("source") or []:
        title = s.get("title") or str(s.get("source_type"))
        info = s.get("info") or {}
        by_name[title] = {
            "view_pct": s.get("value_with_double", s.get("value")),
            "imp_count": info.get("imp_count"),
            "imp_rate": info.get("imp_rate"),
            "view_count": info.get("view_count"),
            "click_rate": info.get("click_rate"),
            "view_time_avg": info.get("view_time_avg"),
            "interaction_rate": info.get("interaction_rate"),
            "like_count": info.get("like_count"),
            "collect_count": info.get("collect_count"),
            "comment_count": info.get("comment_count"),
        }
    return by_name


def analyze_xhs_portrait(portrait_obj: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not portrait_obj:
        return {}
    ages = {x.get("title"): safe_float(x.get("value"), 0.0) for x in (portrait_obj.get("age") or [])}
    genders = {x.get("title"): safe_float(x.get("value"), 0.0) for x in (portrait_obj.get("gender") or [])}
    cities = [(x.get("title"), safe_float(x.get("value"), 0.0)) for x in (portrait_obj.get("city") or [])]
    interests = [(x.get("title"), safe_float(x.get("value"), 0.0)) for x in (portrait_obj.get("interest") or [])]
    if not ages and not cities:
        return {}

    core_age = round((ages.get("25-34") or 0.0) + (ages.get("35-44") or 0.0), 1)
    tier1_overseas = round(sum(v for k, v in cities if k in TIER1_CITIES), 1)
    overseas_pct = round(sum(v for k, v in cities if k == "海外"), 1)
    core_interest_hits = [f"{k}({int(v)}%)" for k, v in interests if k in CORE_INTERESTS]
    male_pct = genders.get("男性")
    female_pct = genders.get("女性")

    if core_age >= 65 and tier1_overseas >= 40 and any("科技" in h for h in core_interest_hits):
        grade = "高纯商单人群"
    elif core_age >= 65 and tier1_overseas >= 25 and core_interest_hits:
        grade = "职场达标但科技偏淡"
    else:
        grade = "泛化漂移警戒"

    return {
        "age_25_44_pct": core_age,
        "tier1_overseas_pct": tier1_overseas,
        "overseas_pct": overseas_pct,
        "male_pct": male_pct,
        "female_pct": female_pct,
        "core_interest_hits": core_interest_hits,
        "top_cities": [f"{k}{int(v)}%" for k, v in cities[:5]],
        "grade": grade,
    }


def non_neg_float(val: Any) -> Optional[float]:
    f = safe_float(val, None)
    return f if (f is not None and f >= 0) else None


def non_neg_int(val: Any, default: int = 0) -> int:
    f = safe_float(val, None)
    return int(round(f)) if (f is not None and f >= 0) else default


def analyze_wx_detail(detail_obj: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not detail_obj:
        return {}
    out: Dict[str, Any] = {}
    lr = detail_obj.get("lost_rate") or {}
    items = lr.get("items") or []
    if items:
        curve = [{"sec": int(x.get("sec", 0)), "rate_pct": round(float(x.get("rate", 0)) * 100, 1)} for x in items]
        out["retention_curve"] = curve
        out["max_lost_sec"] = lr.get("maxLostRateSec")
        out["video_len"] = lr.get("videoLen")
        # 取 0s 后的第一个非零采样点（兼容 17s 的 3s 采样与 26s 的 5s 采样）
        non_zero = [c for c in curve if c["sec"] > 0]
        if non_zero:
            out["early_sec"] = non_zero[0]["sec"]
            out["early_retain_pct"] = non_zero[0]["rate_pct"]

    agg = detail_obj.get("source_aggregate") or {}
    feed_list = agg.get("feedData") or []
    if feed_list:
        tabs = feed_list[0].get("dataByTabtype") or []
        src_browse: Dict[str, int] = {}
        total_browse = 0
        social_browse = 0
        rec_browse = 0
        for t in tabs:
            name = t.get("tabTypeName") or str(t.get("tabType"))
            b_arr = (t.get("data") or {}).get("browse") or []
            s_val = sum(safe_int(x) for x in b_arr)
            if s_val > 0:
                src_browse[name] = s_val
                total_browse += s_val
                if name in ("分享", "朋友♡"):
                    social_browse += s_val
                if name == "推荐":
                    rec_browse += s_val
        if total_browse > 0:
            out["source_browse"] = src_browse
            out["source_total_browse"] = total_browse
            out["social_source_pct"] = round(social_browse / total_browse * 100, 1)
            out["recommend_source_pct"] = round(rec_browse / total_browse * 100, 1)
    return out


def bind_and_update_registry(snapshot: Dict[str, Any], registry: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    changed = False
    videos: List[Dict[str, Any]] = registry.get("videos") or []

    # 1. 小红书视频列表
    xhs = snapshot.get("platforms", {}).get("xiaohongshu", {})
    xhs_notes = [n for n in (xhs.get("notes_list") or []) if (n.get("type") in (2, "video")) and n.get("audit_status") in (0, 1, None)]

    # 2. 视频号列表
    wx = snapshot.get("platforms", {}).get("wechat_channels", {})
    wx_posts = wx.get("stat_post_list") or wx.get("post_list_manage") or []

    # 3. 抖音列表
    dy = snapshot.get("platforms", {}).get("douyin", {})
    dy_works = dy.get("works_manage") or []

    # 4. B站列表（排除旧稿与仅自己可见历史视频）
    bili = snapshot.get("platforms", {}).get("bilibili", {})
    bili_archives = bili.get("archives_list") or []

    def match_video(pub_date: str, title: str, platform: str, pid: str) -> Optional[Dict[str, Any]]:
        # 先精确 ID 命中
        for v in videos:
            if (v.get("platform_ids") or {}).get(platform) == pid:
                return v
        # 再按发布日期(±1天) + 标题相似度匹配
        best = None
        best_score = 0.0
        for v in videos:
            if (v.get("platform_ids") or {}).get(platform):
                continue
            v_date = v.get("publish_date", "")
            date_ok = False
            if v_date and pub_date:
                try:
                    d1 = datetime.date.fromisoformat(v_date)
                    d2 = datetime.date.fromisoformat(pub_date)
                    date_ok = abs((d1 - d2).days) <= 1
                except Exception:
                    pass
            tscore = title_match_score(v.get("title", ""), title)
            # 视频号正文常直接是口播第一句而非标题，若发布日期精确同日且该日仅1条视频也允许高置信匹配
            score = tscore + (0.35 if date_ok else 0.0)
            if v_date == pub_date and platform == "wx":
                same_day_videos = [x for x in videos if x.get("publish_date") == pub_date]
                if len(same_day_videos) == 1:
                    score = max(score, 0.9)
            # 若工作台「确认已发」已预登记同日（±1天）唯一待绑定槽位，小红书优先复用该期号，防重复建账
            if date_ok and platform == "xhs":
                unbound_near = [
                    x for x in videos
                    if not (x.get("platform_ids") or {}).get("xhs")
                    and x.get("publish_date")
                    and abs((datetime.date.fromisoformat(x["publish_date"]) - datetime.date.fromisoformat(pub_date)).days) <= 1
                ]
                if len(unbound_near) == 1 and unbound_near[0] is v:
                    score = max(score, 0.9 if (tscore >= 0.25 or v_date == pub_date) else 0.7)
            if score > best_score and score >= 0.65:
                best_score = score
                best = v
        return best

    def next_video_number() -> int:
        nums = []
        for v in videos:
            m = re.search(r"(\d+)$", str(v.get("id") or ""))
            if m:
                nums.append(int(m.group(1)))
        return (max(nums) if nums else 0) + 1

    # 绑定已有或自动注册新的小红书视频（2026-12-12 之后的主线视频）
    for n in sorted(xhs_notes, key=lambda x: x.get("post_time") or 0):
        nid = n.get("id") or n.get("note_id")
        pub_date = ts_to_date(n.get("post_time"))
        if not nid or not pub_date or pub_date < "2026-12-12":
            continue
        v = match_video(pub_date, n.get("title", ""), "xhs", nid)
        if v:
            v.setdefault("platform_ids", {"xhs": None, "wx": None, "dy": None})
            if v["platform_ids"].get("xhs") != nid:
                v["platform_ids"]["xhs"] = nid
                changed = True
        else:
            next_num = next_video_number()
            videos.append({
                "id": f"视频{next_num}",
                "publish_date": pub_date,
                "title": n.get("title", ""),
                "template": "待标注",
                "benchmark": "待标注",
                "topic_category": "待标注",
                "format": "待标注",
                "eval_result": "待补",
                "boss_prediction": "",
                "platform_ids": {"xhs": nid, "wx": None, "dy": None},
                "notes": "自动发现并注册",
            })
            changed = True

    # 绑定微信视频号
    for wp in wx_posts:
        oid = str(wp.get("objectId") or "")
        pub_date = ts_to_date(wp.get("createTime"))
        if not oid or not pub_date or pub_date < "2026-12-12":
            continue
        v = match_video(pub_date, wp.get("description", ""), "wx", oid)
        if v and v["platform_ids"].get("wx") != oid:
            v["platform_ids"]["wx"] = oid
            changed = True

    # 绑定抖音（按 platform_rules.dy 从视频5/2026-12-16 起算，自动忽略首条猫猫等测试视频）
    dy_rule = (registry.get("platform_rules") or {}).get("dy") or {}
    dy_start_date = dy_rule.get("start_date") or "2026-12-16"
    dy_ignored = {str(x) for x in (dy_rule.get("ignored_ids") or ["7719041488932371889"])}
    for dw in dy_works:
        iid = str(dw.get("item_id") or "")
        pub_date = ts_to_date(dw.get("create_time"))
        if not iid or iid in dy_ignored or not pub_date or pub_date < dy_start_date:
            continue
        v = match_video(pub_date, dw.get("desc", ""), "dy", iid)
        if v and title_match_score(v.get("title", ""), dw.get("desc", "")) >= 0.4:
            if v["platform_ids"].get("dy") != iid:
                v["platform_ids"]["dy"] = iid
                changed = True

    # 绑定 B站（按 platform_rules.bili 从视频6/2026-12-17 起算，自动忽略旧稿与仅自己可见历史视频）
    bili_rule = (registry.get("platform_rules") or {}).get("bili") or {}
    bili_start_date = bili_rule.get("start_date") or "2026-12-17"
    bili_ignored = {
        str(x)
        for x in (
            bili_rule.get("ignored_ids")
            or ["BV1xyxk6YE5S", "BV1s7xq62EVg", "BV1P23CeDEup", "BV1464y1Q766", "BV1ee411p7m1", "BV1at411y7hX"]
        )
    }
    for ba in bili_archives:
        arc = ba.get("Archive") or {}
        bvid = str(arc.get("bvid") or "").strip()
        is_self = bool(arc.get("is_only_self")) or safe_int(arc.get("state"), 0) in (-50, -100) or safe_int(arc.get("state"), 0) <= -100
        pub_date = ts_to_date(arc.get("ptime"))
        if not bvid or bvid in bili_ignored or is_self or not pub_date or pub_date < bili_start_date:
            continue
        v = match_video(pub_date, arc.get("title", ""), "bili", bvid)
        if v and title_match_score(v.get("title", ""), arc.get("title", "")) >= 0.4:
            v.setdefault("platform_ids", {})
            if v["platform_ids"].get("bili") != bvid:
                v["platform_ids"]["bili"] = bvid
                changed = True

    if changed:
        registry["updated_at"] = snapshot.get("date") or datetime.date.today().isoformat()
        registry["videos"] = videos
    return registry, changed


def _carry_stale_account(
    cur_status: Optional[str],
    cur_err: Any,
    prev_acc: Optional[Dict[str, Any]],
    prev_collected_at: Optional[str],
) -> Dict[str, Any]:
    if cur_status == "skipped" and isinstance(prev_acc, dict) and prev_acc.get("fans") is not None:
        out = dict(prev_acc)
        out["status"] = prev_acc.get("status") or "ok"
        out["error"] = prev_acc.get("error")
        if prev_acc.get("stale"):
            out["stale"] = True
            out["stale_from"] = prev_acc.get("stale_from") or prev_collected_at or ""
        else:
            out.pop("stale", None)
            out.pop("stale_from", None)
        return out
    out: Dict[str, Any] = {"status": cur_status, "error": cur_err}
    if isinstance(prev_acc, dict) and prev_acc.get("fans") is not None:
        for k, v in prev_acc.items():
            if k not in ("status", "error", "stale", "stale_from"):
                out[k] = v
        out["stale"] = True
        out["stale_from"] = prev_acc.get("stale_from") or prev_collected_at or ""
    return out


def _pick_carry_account(
    pk: str,
    fallback_acc_map: Dict[str, Any],
    fallback_ts: Optional[str],
    prev_acc_map: Dict[str, Any],
    prev_ts: Optional[str],
) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
    fb = fallback_acc_map.get(pk)
    pv = prev_acc_map.get(pk)
    if isinstance(fb, dict) and fb.get("fans") is not None and not fb.get("stale"):
        return fb, fallback_ts
    if isinstance(pv, dict) and pv.get("fans") is not None:
        return pv, prev_ts
    if isinstance(fb, dict) and fb.get("fans") is not None:
        return fb, fallback_ts
    return None, None


def _pick_carry_video(
    vid: str,
    pk: str,
    fallback_video_map: Dict[str, Any],
    fallback_ts: Optional[str],
    prev_video_map: Dict[str, Any],
    prev_ts: Optional[str],
) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
    fb = (fallback_video_map.get(vid) or {}).get(pk)
    pv = (prev_video_map.get(vid) or {}).get(pk)
    if isinstance(fb, dict) and not fb.get("stale"):
        return fb, fallback_ts
    if isinstance(pv, dict):
        return pv, prev_ts
    if isinstance(fb, dict):
        return fb, fallback_ts
    return None, None


def extract_account_summary(
    snapshot: Dict[str, Any],
    registry: Optional[Dict[str, Any]] = None,
    prev_analysis: Optional[Dict[str, Any]] = None,
    fallback_analysis: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    res: Dict[str, Any] = {}
    prev_acc_map = (prev_analysis or {}).get("account_summary") or {}
    prev_ts = (prev_analysis or {}).get("collected_at")
    fb_acc_map = (fallback_analysis or {}).get("account_summary") or {}
    fb_ts = (fallback_analysis or {}).get("collected_at")
    # 小红书大盘
    xhs = snapshot.get("platforms", {}).get("xiaohongshu", {})
    if xhs.get("status") == "ok":
        pi = (xhs.get("account") or {}).get("personal_info") or {}
        ab = (xhs.get("account") or {}).get("account_base") or {}
        fo = ((xhs.get("account") or {}).get("fans_overall") or {}).get("seven") or {}
        af = ((xhs.get("account") or {}).get("active_fans") or {}).get("seven") or []
        vp = ((xhs.get("account") or {}).get("view_periods") or {}).get("thirty") or []
        asrc = ((xhs.get("account") or {}).get("audience_source") or {}).get("seven") or []

        # 账号5维诊断
        acc_diag = {}
        for item in ab.get("analyse_infos") or []:
            q = item.get("quota")
            if q:
                acc_diag[q] = {
                    "count": item.get("count"),
                    "summary": item.get("summary"),
                    "display": item.get("special_display"),
                }

        seven = ab.get("seven") or {}
        # 计算 24h Top3 活跃时段
        top_hours = sorted(vp, key=lambda x: x.get("count", 0), reverse=True)[:4]
        top_hours_str = [f"{x.get('start_point')}-{x.get('end_point')}点({x.get('count')})" for x in top_hours]

        xhs_fans = pi.get("fans_count")
        if xhs_fans is None:
            xhs_fans = fo.get("fans_count")
        if xhs_fans is None:
            xhs_fans = (((xhs.get("account") or {}).get("fans_overall") or {}).get("thirty") or {}).get("fans_count")
        if xhs_fans is None:
            c_acc, c_ts = _pick_carry_account("xhs", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
            res["xhs"] = _carry_stale_account("empty_account", "账号接口未返回粉丝数", c_acc, c_ts)
        else:
            xhs_faved = pi.get("faved_count")
            if xhs_faved is None:
                xhs_faved = (fb_acc_map.get("xhs") or {}).get("faved_and_liked") or (prev_acc_map.get("xhs") or {}).get("faved_and_liked")

            res["xhs"] = {
                "fans": xhs_fans,
                "faved_and_liked": xhs_faved,
                "rise_fans_7d": fo.get("rise_fans_count"),
                "leave_fans_7d": fo.get("leave_fans_count"),
                "home_views_7d": acc_diag.get("homeView", {}).get("count"),
                "home_views_summary": acc_diag.get("homeView", {}).get("summary"),
                "home_to_fans_rate": seven.get("home_page_transfer_fans_rate") or seven.get("home_to_fans_rate"),
                "active_fans_top": [f"{x.get('name')}({x.get('count')}次)" for x in af[:3]],
                "source_7d": {x.get("title"): x.get("value") for x in asrc},
                "peak_hours_30d": top_hours_str,
                "acc_diag": acc_diag,
            }
    else:
        c_acc, c_ts = _pick_carry_account("xhs", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
        res["xhs"] = _carry_stale_account(xhs.get("status"), xhs.get("error"), c_acc, c_ts)

    # 视频号大盘（若 status=ok 但未采到粉丝数，仍视为异常空采并标记 stale，避免静默覆盖同日有效值）
    wx = snapshot.get("platforms", {}).get("wechat_channels", {})
    if wx.get("status") == "ok":
        acc = wx.get("account") or {}
        fans_num = acc.get("fans_num_exact") or acc.get("fans_count")
        if fans_num is None:
            c_acc, c_ts = _pick_carry_account("wx", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
            res["wx"] = _carry_stale_account("empty_account", "账号接口未返回粉丝数", c_acc, c_ts)
        else:
            notices = wx.get("notifications") or []
            risk_notices = [
                n for n in notices
                if re.search(r"违规|限流|减少推荐|处罚|不适宜|下架|折叠", (n.get("title", "") + n.get("content", "")))
            ]
            td = (acc.get("all_post_total_7d") or {}).get("totalData") or {}
            follow_list = td.get("follow")
            wx_rise_7d = sum(safe_int(x, 0) for x in follow_list) if isinstance(follow_list, list) and follow_list else None
            res["wx"] = {
                "nickname": acc.get("nickname"),
                "fans": safe_int(fans_num, 0),
                "rise_fans_7d": wx_rise_7d,
                "feeds": acc.get("feeds_count"),
                "risk_notices": risk_notices,
                "latest_notice": notices[0].get("title") if notices else None,
            }
    else:
        c_acc, c_ts = _pick_carry_account("wx", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
        res["wx"] = _carry_stale_account(wx.get("status"), wx.get("error"), c_acc, c_ts)

    # 抖音大盘（仅计 platform_rules.dy 起点后的正片作品，排除忽略列表中的测试视频）
    dy = snapshot.get("platforms", {}).get("douyin", {})
    if dy.get("status") == "ok":
        acc = dy.get("account") or {}
        notices = dy.get("notices") or []
        risk_notices = [
            n for n in notices
            if re.search(r"申诉|违规|限流|流量减少|原创性不足|未通过|不适宜", (n.get("title", "") + n.get("content", "")))
        ]
        dy_rule = ((registry or {}).get("platform_rules") or {}).get("dy") or {}
        dy_start_date = dy_rule.get("start_date") or "2026-12-16"
        dy_ignored = {str(x) for x in (dy_rule.get("ignored_ids") or ["7719041488932371889"])}
        valid_dy_works = [
            w for w in (dy.get("works_manage") or [])
            if str(w.get("item_id") or "") not in dy_ignored
            and (not ts_to_date(w.get("create_time")) or ts_to_date(w.get("create_time")) >= dy_start_date)
        ]
        df_metrics = (acc.get("dashboard_fans_7d") or {}).get("metrics") or (acc.get("dashboard_7d") or {}).get("metrics") or []
        dy_rise_7d = next(
            (safe_int(m.get("metric_value"), 0) for m in df_metrics if m.get("english_metric_name") == "net_fans_cnt"),
            None,
        )
        dy_fans = acc.get("follower_count")
        if dy_fans is None:
            c_acc, c_ts = _pick_carry_account("dy", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
            res["dy"] = _carry_stale_account("empty_account", "账号接口未返回粉丝数", c_acc, c_ts)
        else:
            res["dy"] = {
                "nick_name": acc.get("nick_name"),
                "unique_id": acc.get("unique_id"),
                "fans": dy_fans,
                "rise_fans_7d": dy_rise_7d,
                "works_count": len(valid_dy_works),
                "risk_notices": risk_notices[:3],
                "author_diagnosis": acc.get("author_diagnosis"),
            }
    else:
        c_acc, c_ts = _pick_carry_account("dy", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
        res["dy"] = _carry_stale_account(dy.get("status"), dy.get("error"), c_acc, c_ts)

    # B站大盘（绝不混入旧稿累计播放；粉丝取自大盘接口，作品计数仅计有效新稿）
    bili = snapshot.get("platforms", {}).get("bilibili", {})
    if bili.get("status") == "ok":
        bili_rule = ((registry or {}).get("platform_rules") or {}).get("bili") or {}
        bili_start_date = bili_rule.get("start_date") or "2026-12-17"
        bili_ignored = {
            str(x)
            for x in (
                bili_rule.get("ignored_ids")
                or ["BV1xyxk6YE5S", "BV1s7xq62EVg", "BV1P23CeDEup", "BV1464y1Q766", "BV1ee411p7m1", "BV1at411y7hX"]
            )
        }
        valid_bili = []
        for item in bili.get("archives_list") or []:
            arc = item.get("Archive") or {}
            bvid = str(arc.get("bvid") or "").strip()
            is_self = bool(arc.get("is_only_self")) or safe_int(arc.get("state"), 0) == -50 or safe_int(arc.get("state"), 0) <= -100
            pub_date = ts_to_date(arc.get("ptime"))
            if not bvid or bvid in bili_ignored or is_self:
                continue
            if pub_date and pub_date < bili_start_date:
                continue
            valid_bili.append(item)

        acc = bili.get("account") or {}
        fsn = acc.get("fans_stat_num")
        rows: List[Dict[str, Any]] = []
        if isinstance(fsn, list):
            rows = [r for r in fsn if isinstance(r, dict)]
        elif isinstance(fsn, dict):
            for k in ("list", "result", "daily", "items", "stat_list"):
                if isinstance(fsn.get(k), list):
                    rows = [r for r in fsn.get(k) if isinstance(r, dict)]
                    break
            if not rows and ("all_fans" in fsn or "follow" in fsn or "fans" in fsn):
                rows = [fsn]
        rows = sorted(rows, key=lambda r: str(r.get("log_date") or r.get("date") or ""))

        bili_fans: Optional[int] = None
        bili_rise_7d: Optional[int] = None
        if rows:
            last_row = rows[-1]
            if last_row.get("all_fans") is not None:
                bili_fans = safe_int(last_row.get("all_fans"), 0)
            elif last_row.get("fans") is not None:
                bili_fans = safe_int(last_row.get("fans"), 0)
            recent_rows = rows[-7:]
            if any(r.get("follow") is not None or r.get("unfollow") is not None for r in recent_rows):
                bili_rise_7d = sum(safe_int(r.get("follow"), 0) - safe_int(r.get("unfollow"), 0) for r in recent_rows)

        if bili_fans is None:
            home_d = acc.get("home") or {}
            vm = (home_d.get("video") or {}).get("metrics")
            if isinstance(vm, list):
                for m in vm:
                    if isinstance(m, dict) and ("粉" in str(m.get("title") or m.get("name") or "") or m.get("key") == "fans"):
                        val = m.get("value") if m.get("value") is not None else m.get("count")
                        if val is not None:
                            bili_fans = safe_int(val, 0)
                            break
            elif isinstance(vm, dict):
                if vm.get("fans") is not None:
                    bili_fans = safe_int(vm.get("fans"), 0)
                elif isinstance(vm.get("fan"), dict) and vm["fan"].get("total") is not None:
                    bili_fans = safe_int(vm["fan"].get("total"), 0)
            if bili_fans is None and isinstance(home_d.get("fans"), (int, float)):
                bili_fans = safe_int(home_d.get("fans"), 0)

        up_st = acc.get("up_status") or {}
        blocked = bool(up_st.get("blocked") or up_st.get("is_blocked"))
        nav_info = acc.get("nav") or {}
        if bili_fans is None:
            c_acc, c_ts = _pick_carry_account("bili", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
            res["bili"] = _carry_stale_account("empty_account", "账号接口未返回粉丝数", c_acc, c_ts)
        else:
            raw_fans = bili_fans
            fans_offset = safe_int(bili_rule.get("fans_offset"), 75)
            full_thresh = safe_int(bili_rule.get("fans_full_threshold"), 1000)
            if raw_fans > full_thresh:
                counted_fans = raw_fans
                applied_offset = 0
            else:
                counted_fans = max(0, raw_fans - fans_offset)
                applied_offset = fans_offset
            res["bili"] = {
                "uname": nav_info.get("uname") or "",
                "mid": nav_info.get("mid"),
                "fans": counted_fans,
                "raw_fans": raw_fans,
                "fans_offset": applied_offset,
                "fans_full_threshold": full_thresh,
                "rise_fans_7d": bili_rise_7d,
                "works_count": len(valid_bili),
                "blocked": blocked,
            }
    else:
        c_acc, c_ts = _pick_carry_account("bili", fb_acc_map, fb_ts, prev_acc_map, prev_ts)
        res["bili"] = _carry_stale_account(bili.get("status"), bili.get("error"), c_acc, c_ts)
    return res


def analyze_all(
    snapshot: Dict[str, Any],
    prev_snapshot: Optional[Dict[str, Any]],
    registry: Dict[str, Any],
    prev_analysis: Optional[Dict[str, Any]] = None,
    fallback_analysis: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    now_dt = datetime.datetime.strptime(snapshot["collected_at"], "%Y-%m-%d %H:%M:%S")
    window_days = int(registry.get("active_window_days") or snapshot.get("active_days") or 7)
    window_hours = window_days * 24.0
    prev_video_map = {
        v["id"]: v
        for v in ((prev_analysis or {}).get("videos") or [])
        if isinstance(v, dict) and v.get("id")
    }
    fallback_video_map = {
        v["id"]: v
        for v in ((fallback_analysis or {}).get("videos") or [])
        if isinstance(v, dict) and v.get("id")
    }
    fallback_collected_at = (fallback_analysis or {}).get("collected_at") or ""
    xhs = snapshot.get("platforms", {}).get("xiaohongshu", {})
    wx = snapshot.get("platforms", {}).get("wechat_channels", {})
    dy = snapshot.get("platforms", {}).get("douyin", {})
    bili = snapshot.get("platforms", {}).get("bilibili", {})

    bili_rule = (registry.get("platform_rules") or {}).get("bili") or {}
    bili_start_date = bili_rule.get("start_date") or "2026-12-17"
    bili_ignored = {
        str(x)
        for x in (
            bili_rule.get("ignored_ids")
            or ["BV1xyxk6YE5S", "BV1s7xq62EVg", "BV1P23CeDEup", "BV1464y1Q766", "BV1ee411p7m1", "BV1at411y7hX"]
        )
    }
    bili_arch_map = {}
    for ba in bili.get("archives_list") or []:
        arc = ba.get("Archive") or {}
        bvid = str(arc.get("bvid") or "").strip()
        is_self = bool(arc.get("is_only_self")) or safe_int(arc.get("state"), 0) == -50 or safe_int(arc.get("state"), 0) <= -100
        pub_d = ts_to_date(arc.get("ptime"))
        if not bvid or bvid in bili_ignored or is_self or (pub_d and pub_d < bili_start_date):
            continue
        bili_arch_map[bvid] = ba
    bili_det_map = bili.get("work_details") or {}

    xhs_list_map = {(n.get("id") or n.get("note_id")): n for n in (xhs.get("notes_list") or [])}
    xhs_posted_map = {n.get("id"): n for n in (xhs.get("posted_status") or []) if n.get("id")}
    xhs_det_map = xhs.get("note_details") or {}

    wx_stat_map = {str(p.get("objectId")): p for p in (wx.get("stat_post_list") or []) if p.get("objectId")}
    wx_mgr_map = {str(p.get("objectId")): p for p in (wx.get("post_list_manage") or []) if p.get("objectId")}
    wx_det_map = wx.get("post_details") or {}

    dy_mgr_map = {str(w.get("item_id")): w for w in (dy.get("works_manage") or []) if w.get("item_id")}
    dy_det_map = dy.get("work_details") or {}

    # 上一次快照的小红书/视频号观看映射（算增量）
    prev_xhs_views: Dict[str, int] = {}
    prev_wx_plays: Dict[str, int] = {}
    if prev_snapshot:
        for n in (prev_snapshot.get("platforms", {}).get("xiaohongshu", {}).get("notes_list") or []):
            nid = n.get("id") or n.get("note_id")
            if nid:
                prev_xhs_views[nid] = safe_int(n.get("read_count"))
        for p in (prev_snapshot.get("platforms", {}).get("wechat_channels", {}).get("stat_post_list") or []):
            oid = str(p.get("objectId") or "")
            if oid:
                prev_wx_plays[oid] = safe_int(p.get("dom_play") or p.get("readCount"))

    account_summary = extract_account_summary(
        snapshot,
        registry,
        prev_analysis=prev_analysis,
        fallback_analysis=fallback_analysis,
    )
    plat_statuses = {
        "xhs": xhs.get("status") or "error",
        "wx": wx.get("status") or "error",
        "dy": dy.get("status") or "error",
        "bili": bili.get("status") or "error",
    }
    prev_collected_at = (prev_analysis or {}).get("collected_at") or ""
    alerts: List[str] = []
    for pk, label in (("dy", "抖音"), ("wx", "视频号"), ("xhs", "小红书"), ("bili", "B站")):
        if account_summary.get(pk, {}).get("status") == "empty_account" and plat_statuses.get(pk) == "ok":
            alerts.append(f"[{label}采集异常] 账号接口未返回粉丝数，已沿用最近有效数据")
    video_reports: List[Dict[str, Any]] = []

    # 账号级风控与登录态告警
    for key, label in (("dy", "抖音"), ("wx", "视频号"), ("xhs", "小红书"), ("bili", "B站")):
        st = (account_summary.get(key) or {}).get("status")
        err_txt = str((account_summary.get(key) or {}).get("error") or "")[:90]
        if st == "auth_expired":
            alerts.append(f"[{label}登录过期] 请在 ego lite 中重新登录后补采")
        elif st == "incomplete":
            alerts.append(f"[{label}采集不完整] {err_txt or '部分预期数据未采齐，已沿用最近有效值'}")
        elif st in ("risk_blocked", "cooldown_skipped"):
            alerts.append(f"[{label}风控冷却] {err_txt or '已自动跳过，待人工核查后手动补采'}")
        elif st == "error":
            alerts.append(f"[{label}采集失败] {err_txt[:80]}")
    if (account_summary.get("bili") or {}).get("blocked"):
        alerts.append("[B站账号限流/封禁提示] 创作中心返回 blocked 状态，请排查账号异常")
    for n in account_summary.get("wx", {}).get("risk_notices") or []:
        alerts.append(f"[视频号告警] {n.get('title')}: {n.get('content','')[:80]}")
    # 抖音只报近 24h 内新审核/限流通知（避免重复刷已知历史）
    for n in account_summary.get("dy", {}).get("risk_notices") or []:
        ndt = ts_to_dt(n.get("create_time"))
        if ndt and (now_dt - ndt).total_seconds() <= 36 * 3600:
            alerts.append(f"[抖音近期审核] {n.get('title')} ({ndt.strftime('%m-%d %H:%M')}): {n.get('content','').replace(chr(10),' ')[:90]}")

    for v in registry.get("videos") or []:
        vid = v["id"]
        pids = v.get("platform_ids") or {}
        xid, wid, did, bid = pids.get("xhs"), pids.get("wx"), pids.get("dy"), pids.get("bili")
        if bid and str(bid) in bili_ignored:
            bid = None

        # 精确推算视频已发布时长（用于判断单期视频是否已满统计窗口，满 7 天自动封账冻结）
        probe_dt = None
        if xid:
            nl_p = xhs_list_map.get(xid) or {}
            det_p = xhs_det_map.get(xid) or {}
            probe_dt = ts_to_dt(nl_p.get("post_time") or det_p.get("post_time"))
        if not probe_dt and wid:
            ws_p = wx_stat_map.get(wid) or wx_mgr_map.get(wid) or {}
            probe_dt = ts_to_dt(ws_p.get("createTime"))
        if not probe_dt and did:
            dm_p = dy_mgr_map.get(did) or {}
            probe_dt = ts_to_dt(dm_p.get("create_time"))
        if not probe_dt and bid:
            bp = (bili_arch_map.get(bid) or {}).get("Archive") or {}
            probe_dt = ts_to_dt(bp.get("ptime"))

        probe_age_hours: Optional[float] = None
        if probe_dt:
            probe_age_hours = round((now_dt - probe_dt).total_seconds() / 3600.0, 1)
        elif v.get("publish_date"):
            try:
                pub_d = datetime.date.fromisoformat(v["publish_date"])
                probe_age_hours = float((now_dt.date() - pub_d).days * 24)
            except Exception:
                probe_age_hours = None

        window_closed = probe_age_hours is not None and probe_age_hours > window_hours
        if window_closed and vid in prev_video_map:
            frozen_rep = json.loads(json.dumps(prev_video_map[vid], ensure_ascii=False))
            frozen_rep["stat_frozen"] = True
            frozen_rep["window_closed"] = True
            frozen_rep["stat_window_days"] = window_days
            if not frozen_rep.get("frozen_at"):
                frozen_rep["frozen_at"] = (prev_analysis or {}).get("collected_at") or snapshot.get("collected_at")
            video_reports.append(frozen_rep)
            continue

        rep: Dict[str, Any] = {
            "id": vid,
            "publish_date": v.get("publish_date"),
            "title": v.get("title"),
            "template": v.get("template"),
            "benchmark": v.get("benchmark"),
            "topic_category": v.get("topic_category"),
            "age_hours": probe_age_hours,
            "stat_window_days": window_days,
            "stat_frozen": bool(window_closed),
            "window_closed": bool(window_closed),
            "risk_flags": [],
            "xhs": None,
            "wx": None,
            "dy": None,
            "bili": None,
            "quadrant": "冷启动观察中",
            "action_hint": "",
        }
        if window_closed:
            rep["frozen_at"] = snapshot.get("collected_at")

        # --- 小红书解析 ---
        if xid and (xid in xhs_list_map or xid in xhs_det_map):
            nl = xhs_list_map.get(xid) or {}
            pm = xhs_posted_map.get(xid) or {}
            det = xhs_det_map.get(xid) or {}
            base = det.get("base") or {}
            pdt = ts_to_dt(nl.get("post_time") or det.get("post_time"))
            if pdt:
                rep["age_hours"] = round((now_dt - pdt).total_seconds() / 3600.0, 1)

            diag5 = parse_xhs_diag5(det.get("diag5_text") or {})
            trend_a = analyze_xhs_trend(det.get("trend"))
            src_a = analyze_xhs_source(det.get("source"))
            port_a = analyze_xhs_portrait(det.get("portrait"))

            views = non_neg_int(nl.get("read_count") if nl.get("read_count") is not None else base.get("view_count"))
            imp = non_neg_int(nl.get("imp_count") if nl.get("imp_count") is not None else base.get("imp_count"))
            likes = non_neg_int(nl.get("like_count") if nl.get("like_count") is not None else base.get("like_count"))
            favs = non_neg_int(nl.get("fav_count") if nl.get("fav_count") is not None else base.get("collect_count"))
            comments = non_neg_int(nl.get("comment_count") if nl.get("comment_count") is not None else base.get("comment_count"))
            shares = non_neg_int(nl.get("share_count") if nl.get("share_count") is not None else base.get("share_count"))
            raw_rf = nl.get("increase_fans_count") if nl.get("increase_fans_count") is not None else base.get("rise_fans_count")
            _rf_num = safe_float(raw_rf, -1)
            rise_fans = non_neg_int(raw_rf, 0) if (_rf_num is not None and _rf_num >= 0) else None

            ctr = non_neg_float(diag5.get("流量转化", {}).get("value"))
            if ctr is None and nl.get("coverClickRate") is not None and float(nl["coverClickRate"]) >= 0:
                ctr = round(float(nl["coverClickRate"]) * 100, 1)
            exit2s = non_neg_float(base.get("exit_view2s_rate"))
            fin5s = non_neg_float(base.get("finish5s_rate")) or non_neg_float(diag5.get("开头吸引力", {}).get("value"))
            fin_rate = non_neg_float(base.get("finish_rate") or base.get("video_finish_rate") or base.get("finish_view_rate"))
            avg_sec = non_neg_float(diag5.get("内容深度", {}).get("value")) or non_neg_float(nl.get("view_time_avg"))
            inter_rate = non_neg_float(diag5.get("互动表现", {}).get("value"))
            inter_beat = non_neg_float(diag5.get("互动表现", {}).get("beat_pct"))
            quality_score = non_neg_float(diag5.get("视频画质", {}).get("value"))
            fav_like_ratio = round(favs / likes, 2) if likes > 0 else None

            # 风控检查
            if pm.get("permission_code") not in (None, 0):
                rep["risk_flags"].append(f"小红书权限异常:{pm.get('permission_msg') or pm.get('permission_code')}")
            if (rep["age_hours"] or 0) >= 24 and imp < 300 and views < 100 and not rep.get("window_closed"):
                flag_msg = f"小红书24h低曝光疑似限流（曝光{imp}/观看{views}）"
                rep["risk_flags"].append(flag_msg)
                alerts.append(f"[{vid}] {flag_msg}")

            # 24h 低点击初诊提醒
            if (rep["age_hours"] or 0) >= 18 and (rep["age_hours"] or 0) <= 60 and ctr is not None and ctr < 3.5 and imp >= 500:
                alerts.append(f"[{vid}] 小红书封面点击率 {ctr}% (<3.5%红线，曝光{imp})，优先评估换封面")

            rep["xhs"] = {
                "imp": imp,
                "views": views,
                "delta_views": (views - prev_xhs_views[xid]) if xid in prev_xhs_views else None,
                "ctr_pct": ctr,
                "ctr_median": diag5.get("流量转化", {}).get("median"),
                "ctr_beat_pct": diag5.get("流量转化", {}).get("beat_pct"),
                "exit2s_pct": exit2s,
                "finish5s_pct": fin5s,
                "finish5s_median": diag5.get("开头吸引力", {}).get("median"),
                "finish_rate_pct": fin_rate,
                "avg_sec": avg_sec,
                "quality_score": quality_score,
                "likes": likes,
                "favs": favs,
                "fav_like_ratio": fav_like_ratio,
                "comments": comments,
                "shares": shares,
                "share_rate_pct": round(shares / views * 100, 2) if views > 0 else 0.0,
                "rise_fans": rise_fans,
                "interaction_rate_pct": inter_rate,
                "interaction_beat_pct": inter_beat,
                "diag5": diag5,
                "trend": trend_a,
                "sources": src_a,
                "portrait": port_a,
            }

        # --- 微信视频号解析 ---
        if wid and (wid in wx_stat_map or wid in wx_mgr_map):
            ws = wx_stat_map.get(wid) or {}
            wm = wx_mgr_map.get(wid) or {}
            wd = wx_det_map.get(wid) or {}
            plays = safe_int(ws.get("dom_play") or ws.get("readCount") or wm.get("readCount"))
            rec_heart = safe_int(ws.get("dom_recommend") or ws.get("likeCount") or wm.get("likeCount"))  # 小红心推荐
            thumb_like = safe_int(ws.get("dom_like_thumb") or ws.get("favCount") or wm.get("favCount")) # 大拇指点赞
            comments = safe_int(ws.get("dom_comment") or ws.get("commentCount") or wm.get("commentCount"))
            follows = safe_int(ws.get("dom_follow"), 0)
            forwards = safe_int(ws.get("dom_share") or ws.get("forwardCount") or wm.get("forwardCount")) # 转发聊天/朋友圈
            comp_rate = safe_float(ws.get("dom_completion_rate"))
            avg_sec = safe_float(ws.get("dom_avg_play_sec"))
            forward_rate = round(forwards / plays * 100, 2) if plays > 0 else 0.0
            # 定稿口径：广义社交扩散率 = (转发 + 小红心推荐) ÷ 播放，原分项均保留
            social_spread_rate = round((forwards + rec_heart) / plays * 100, 2) if plays > 0 else 0.0
            wx_det_a = analyze_wx_detail(wd)

            if wm.get("status") not in (None, 1):
                rep["risk_flags"].append(f"视频号状态异常(status={wm.get('status')})")

            rep["wx"] = {
                "plays": plays,
                "delta_plays": (plays - prev_wx_plays[wid]) if wid in prev_wx_plays else None,
                "completion_rate_pct": comp_rate,
                "avg_sec": avg_sec,
                "recommend_heart": rec_heart,
                "thumb_like": thumb_like,
                "comments": comments,
                "follows": follows,
                "forwards": forwards,
                "forward_rate_pct": forward_rate,
                "social_spread_rate_pct": social_spread_rate,
                "detail": wx_det_a,
            }

        # --- 抖音解析 ---
        if did and (did in dy_mgr_map or did in dy_det_map):
            dm = dy_mgr_map.get(did) or {}
            dd = dy_det_map.get(did) or {}
            st = dm.get("statistics") or {}
            mget_m = ((dd.get("mget") or {}).get("metrics")) or {}
            b2 = non_neg_float(mget_m.get("bounce_rate_2s"))
            f5 = non_neg_float(mget_m.get("completion_rate_5s"))
            cr = non_neg_float(mget_m.get("completion_rate"))
            favs = safe_int(mget_m.get("favorite_count"), 0)
            avg_s = non_neg_float(mget_m.get("avg_view_second"))
            sub_cnt = safe_int(mget_m.get("subscribe_count"), 0)
            unsub_cnt = safe_int(mget_m.get("unsubscribe_count"), 0)
            dy_plays = safe_int(st.get("play_count"))
            dy_likes = safe_int(st.get("digg_count"))
            dy_comments = safe_int(st.get("comment_count"))
            dy_shares = safe_int(st.get("share_count"))
            dy_stale = False
            if (not st) or dy_plays == 0:
                prev_dy, prev_dy_ts = _pick_carry_video(vid, "dy", fallback_video_map, fallback_collected_at, prev_video_map, prev_collected_at)
                if isinstance(prev_dy, dict) and safe_int(prev_dy.get("plays")) > 0 and (not st):
                    dy_plays = safe_int(prev_dy.get("plays"))
                    dy_stale = True
                    if dy_likes == 0:
                        dy_likes = safe_int(prev_dy.get("likes"))
                    if dy_comments == 0:
                        dy_comments = safe_int(prev_dy.get("comments"))
                    if dy_shares == 0:
                        dy_shares = safe_int(prev_dy.get("shares"))
            rep["dy"] = {
                "plays": dy_plays,
                "stale": dy_stale,
                "likes": dy_likes,
                "favs": favs,
                "comments": dy_comments,
                "shares": dy_shares,
                "exit2s_pct": round(b2 * 100, 1) if b2 is not None else None,
                "finish5s_pct": round(f5 * 100, 1) if f5 is not None else None,
                "completion_rate_pct": round(cr * 100, 1) if cr is not None else None,
                "avg_sec": round(avg_s, 1) if avg_s is not None else None,
                "net_fans": sub_cnt - unsub_cnt,
                "status_desc": dm.get("item_status_desc") or "",
                "punish_info": dm.get("punish_info"),
                "play_source": dd.get("play_source"),
            }
            if dm.get("punish_info"):
                rep["risk_flags"].append(f"抖音判罚:{dm.get('punish_info')}")

        # --- B站解析（严格只纳 start_date 后的有效新稿；所有 T+1 比率先校验不在 not_ready_field） ---
        if bid and (bid in bili_arch_map or bid in bili_det_map):
            ba = bili_arch_map.get(bid) or {}
            arc = ba.get("Archive") or {}
            bst = ba.get("stat") or {}
            bd = bili_det_map.get(bid) or {}
            ov = bd.get("overview") or {}
            ov_st = ov.get("stat") or {}
            cmp_d = bd.get("compare") or {}
            cmp_list = [x for x in (cmp_d.get("list") or []) if isinstance(x, dict)]
            if not cmp_list:
                cmp_list = [
                    x
                    for x in (((bili.get("account") or {}).get("recent_compare") or {}).get("list") or [])
                    if isinstance(x, dict) and str(x.get("bvid") or "") == bid
                ]
            cmp_item = next((x for x in cmp_list if str(x.get("bvid") or "") == bid), {})
            cmp_st = cmp_item.get("stat") or cmp_d.get("stat") or {}
            not_ready = {str(f) for f in (cmp_st.get("not_ready_field") or cmp_d.get("not_ready_field") or [])}
            t1_pending = ("crash_rate" in not_ready) or ("full_play_ratio" in not_ready)
            lim = bd.get("limit") or {}
            pa = bd.get("play_analyze") or {}
            grp = bd.get("graph") or {}
            tf = bd.get("trans_fans") or {}

            def bili_rate(field: str, decimals: int = 1) -> Optional[float]:
                if not cmp_st or field in not_ready:
                    return None
                val = non_neg_float(cmp_st.get(field))
                if val is None:
                    return None
                if val == 0 and t1_pending and field in ("tm_rate", "tm_pass_rate", "tm_star"):
                    return None
                return round(val / 100.0, decimals)

            plays = max(safe_int(bst.get("view")), safe_int(ov_st.get("play")), safe_int(cmp_st.get("play")))
            likes = max(safe_int(bst.get("like")), safe_int(ov_st.get("like")), safe_int(cmp_st.get("like")))
            favs = max(safe_int(bst.get("favorite")), safe_int(ov_st.get("fav")), safe_int(cmp_st.get("fav")))
            coins = max(safe_int(bst.get("coin")), safe_int(ov_st.get("coin")), safe_int(cmp_st.get("coin")))
            shares = max(safe_int(bst.get("share")), safe_int(ov_st.get("share")), safe_int(cmp_st.get("share")))
            comments = safe_int(bst.get("reply"))
            danmaku = safe_int(bst.get("danmaku"))

            avg_s = None
            if cmp_st and "avg_play_time_int" not in not_ready:
                raw_avg = non_neg_float(cmp_st.get("avg_play_time_int"))
                if raw_avg is not None and raw_avg > 0:
                    avg_s = round(raw_avg, 1)
            if avg_s is None and non_neg_float(ov_st.get("play_avg_duration")):
                av2 = non_neg_float(ov_st.get("play_avg_duration"))
                if av2 is not None and av2 > 0:
                    avg_s = round(av2, 1)

            ptf = tf.get("play_trans_fan") or {}
            if ptf.get("total_new_attention_cnt") is not None:
                net_fans = safe_int(ptf.get("total_new_attention_cnt"), 0) - safe_int(ov_st.get("unfollow"), 0)
            elif "total_new_attention_cnt" not in not_ready and cmp_st.get("total_new_attention_cnt") is not None:
                net_fans = safe_int(cmp_st.get("total_new_attention_cnt"), 0) - safe_int(cmp_st.get("unfollow"), 0)
            elif ov_st.get("fan") is not None or ov_st.get("unfollow") is not None:
                net_fans = safe_int(ov_st.get("fan"), 0) - safe_int(ov_st.get("unfollow"), 0)
            else:
                net_fans = 0

            lim_state = safe_int(lim.get("limit_state"), 0)
            lim_reason = str(lim.get("limit_reason") or "").strip()
            if lim_state > 0 or lim_reason:
                rep["risk_flags"].append(f"B站限流:{lim_reason or lim_state}")

            ret_curve = []
            raw_vq = grp.get("viewer_quit")
            if isinstance(raw_vq, dict):
                for sec_k, pct_val in sorted(raw_vq.items(), key=lambda kv: safe_int(kv[0], 0)):
                    vv = non_neg_float(pct_val)
                    if vv is not None:
                        ret_curve.append({"sec": safe_int(sec_k, 0), "rate_pct": round(vv / 100.0, 1)})
            elif isinstance(raw_vq, list):
                for idx_q, item_q in enumerate(raw_vq):
                    if isinstance(item_q, dict):
                        sec_v = safe_int(item_q.get("duration_key") or item_q.get("second") or item_q.get("x") or idx_q * 10, idx_q * 10)
                        raw_v = item_q.get("num") if item_q.get("num") is not None else (item_q.get("value") if item_q.get("value") is not None else item_q.get("y"))
                        vv = non_neg_float(raw_v)
                        if vv is not None:
                            ret_curve.append({"sec": sec_v, "rate_pct": round(vv / 100.0, 1)})
                    elif isinstance(item_q, (int, float)) and item_q >= 0:
                        ret_curve.append({"sec": idx_q * 10, "rate_pct": round(float(item_q) / 100.0, 1)})

            rep["bili"] = {
                "bvid": bid,
                "plays": plays,
                "likes": likes,
                "favs": favs,
                "coins": coins,
                "shares": shares,
                "comments": comments,
                "danmaku": danmaku,
                "ctr_pct": bili_rate("tm_rate", 2),
                "tm_pass_pct": bili_rate("tm_pass_rate", 1),
                "exit3s_pct": bili_rate("crash_rate", 1),
                "crash_p50_pct": bili_rate("crash_p50", 1),
                "interact_rate_pct": bili_rate("interact_rate", 2),
                "completion_rate_pct": bili_rate("full_play_ratio", 1),
                "play_trans_fan_pct": bili_rate("play_trans_fan_rate", 2),
                "avg_sec": avg_s,
                "net_fans": net_fans,
                "not_ready_fields": sorted(not_ready),
                "limit_state": lim_state,
                "limit_reason": lim_reason,
                "state_desc": arc.get("state_desc") or "开放浏览",
                "audience_tip": (pa.get("arc_audience") or {}).get("tip") or "",
                "trans_fan_tip": ptf.get("tip") or "",
                "quit_info": grp.get("quit_info"),
                "retention_curve": ret_curve,
            }

        # --- 当某端本次采集失败/登录过期，或活跃期内刚滑出平台默认近7条列表时，优先沿用同日有效实测数据（其次前一日）并标记 stale ---
        for pk in ("xhs", "wx", "dy", "bili"):
            has_pid = bool(pids.get(pk))
            acc_empty = account_summary.get(pk, {}).get("status") == "empty_account"
            if rep[pk] is None and (plat_statuses.get(pk) != "ok" or acc_empty or (not window_closed and has_pid)):
                prev_p, carry_ts = _pick_carry_video(vid, pk, fallback_video_map, fallback_collected_at, prev_video_map, prev_collected_at)
                if isinstance(prev_p, dict):
                    carried = json.loads(json.dumps(prev_p, ensure_ascii=False))
                    if "delta_views" in carried:
                        carried["delta_views"] = None
                    if "delta_plays" in carried:
                        carried["delta_plays"] = None
                    if plat_statuses.get(pk) == "skipped":
                        if prev_p.get("stale"):
                            carried["stale"] = True
                            carried["stale_status"] = prev_p.get("stale_status") or "skipped"
                            carried["stale_from"] = prev_p.get("stale_from") or carry_ts
                        else:
                            carried.pop("stale", None)
                            carried.pop("stale_status", None)
                            carried.pop("stale_from", None)
                    else:
                        carried["stale"] = True
                        carried["stale_status"] = (
                            plat_statuses[pk]
                            if plat_statuses.get(pk) != "ok"
                            else ("empty_account" if acc_empty else "list_truncated")
                        )
                        carried["stale_from"] = prev_p.get("stale_from") or carry_ts
                    rep[pk] = carried

        # --- 跨端四象限与动作建议自动判定 ---
        age_h = rep["age_hours"] or 0.0
        xr = rep["xhs"]
        wr = rep["wx"]
        if rep["risk_flags"]:
            rep["quadrant"] = "第0层风控拦截"
            rep["action_hint"] = "先处理风控/形态问题，不拿内容漏斗误归因"
        elif age_h < 18:
            rep["quadrant"] = "冷启动观察中(<24h)"
            rep["action_hint"] = "等满24h看小红书双列点击与Δ留存、视频号社交扩散率"
        else:
            x_strong = bool(xr and ((xr.get("interaction_beat_pct") or 0) >= 65 or (xr.get("ctr_pct") or 0) >= 5.5) and (xr.get("trend", {}).get("deltas", {}).get("5", {}).get("delta", -99) >= -5))
            w_strong = bool(wr and (wr.get("social_spread_rate_pct") or 0) >= 2.0 and (wr.get("plays") or 0) >= 500)
            if x_strong and w_strong:
                rep["quadrant"] = "A·三端齐飞(母体真爆款)"
                rep["action_hint"] = "80/20连续复打2-3条同母题，升格王牌模板"
            elif x_strong and not w_strong:
                rep["quadrant"] = "B·小红书强×视频号弱"
                rep["action_hint"] = "小红书端表现突出，重点继续补封面点击与前2s"
            elif (not x_strong) and w_strong:
                rep["quadrant"] = "C·视频号强×小红书弱(泛大众题)"
                rep["action_hint"] = "微信转发香但小红书偏弱，复盘封面与前2s如何放大到小红书"
            else:
                # 细看是小红书互动好但留存/点击差
                if xr and (xr.get("interaction_beat_pct") or 0) >= 65:
                    rep["quadrant"] = "D·内容承接好但入口/赛道基准压制"
                    rep["action_hint"] = "内容本身有用但泛题材赛道基准太卷，按计划切护城河工具+口播录屏"
                else:
                    rep["quadrant"] = "待定性/双弱"
                    rep["action_hint"] = "复盘选题切口与第1-2s画面抓停，不继续沿用"

        video_reports.append(rep)

    return {
        "date": snapshot.get("date"),
        "collected_at": snapshot.get("collected_at"),
        "mode": snapshot.get("mode"),
        "active_window_days": window_days,
        "account_summary": account_summary,
        "alerts": alerts,
        "videos": video_reports,
    }


def format_ledger_real_data_cell(rep: Dict[str, Any], collected_short: str, mode: str) -> str:
    parts = []
    age_tag = f"{int(round(rep['age_hours']))}h" if rep.get("age_hours") is not None else "实时"
    mode_tag = "早间实时" if mode == "morning" else "全量"
    header = f"**{age_tag}（{collected_short} {mode_tag}）**："

    def _stale_tag(pdata: Dict[str, Any]) -> str:
        if not pdata.get("stale"):
            return ""
        sf = str(pdata.get("stale_from") or "")
        return f"(沿用{sf[5:10]})" if len(sf) >= 10 else "(沿用)"

    xr = rep.get("xhs")
    if xr:
        x_bits = []
        if xr.get("imp"):
            x_bits.append(f"{xr['imp']:,}曝光")
        x_bits.append(f"{xr['views']:,}观")
        if xr.get("ctr_pct") is not None:
            med = f"(中位{xr['ctr_median']}%)" if xr.get("ctr_median") else ""
            x_bits.append(f"点击{xr['ctr_pct']}%{med}")
        if xr.get("exit2s_pct") is not None:
            x_bits.append(f"2s退{xr['exit2s_pct']}%")
        if xr.get("finish5s_pct") is not None:
            x_bits.append(f"5s完播{xr['finish5s_pct']}%")
        if xr.get("avg_sec") is not None:
            x_bits.append(f"均时{xr['avg_sec']}s")
        fl = f"(藏赞{xr['fav_like_ratio']})" if xr.get("fav_like_ratio") else ""
        x_bits.append(f"{xr['likes']}赞/{xr['favs']}藏{fl}/{xr['comments']}评/{xr['shares']}转")
        if xr.get("interaction_rate_pct") is not None:
            bt = f",超{int(xr['interaction_beat_pct'])}%" if xr.get("interaction_beat_pct") else ""
            x_bits.append(f"互动{xr['interaction_rate_pct']}%({bt.lstrip(',')})" if bt else f"互动{xr['interaction_rate_pct']}%")
        if xr.get("rise_fans") is not None:
            x_bits.append(f"+{xr['rise_fans']}粉")
        parts.append(f"①小红书{_stale_tag(xr)} " + " / ".join(x_bits))

    wr = rep.get("wx")
    if wr:
        w_bits = [f"{wr['plays']:,}播"]
        if wr.get("completion_rate_pct") is not None:
            w_bits.append(f"完播{wr['completion_rate_pct']}%")
        if wr.get("avg_sec") is not None:
            w_bits.append(f"均时{wr['avg_sec']}s")
        w_bits.append(
            f"小红心{wr['recommend_heart']}/赞{wr['thumb_like']}/评{wr['comments']}/转发{wr['forwards']}(广义扩散**{wr['social_spread_rate_pct']}%**)/+{wr['follows']}粉"
        )
        parts.append(f"②视频号{_stale_tag(wr)} " + " / ".join(w_bits))

    dr = rep.get("dy")
    if dr:
        parts.append(f"③抖音{_stale_tag(dr)} {dr['plays']}播/{dr['likes']}赞/{dr['comments']}评/{dr['shares']}转({dr.get('status_desc') or '正常'})")

    br = rep.get("bili")
    if br:
        b_bits = [f"{br['plays']:,}播"]
        if br.get("ctr_pct") is not None:
            b_bits.append(f"点击{br['ctr_pct']}%")
        if br.get("exit3s_pct") is not None:
            b_bits.append(f"3s跳{br['exit3s_pct']}%")
        if br.get("completion_rate_pct") is not None:
            b_bits.append(f"完播{br['completion_rate_pct']}%")
        b_bits.append(f"{br['likes']}赞/{br['favs']}藏/{br['coins']}币")
        parts.append(f"④B站{_stale_tag(br)} " + " / ".join(b_bits))

    if not parts:
        return "待回填"
    return header + "；".join(parts)


def build_deep_panel_markdown(analysis: Dict[str, Any]) -> str:
    acc = analysis["account_summary"]
    xa = acc.get("xhs") or {}
    wa = acc.get("wx") or {}
    da = acc.get("dy") or {}
    ba = acc.get("bili") or {}

    window_days = int(analysis.get("active_window_days") or 7)
    wa_fans = wa.get("fans")
    if wa_fans is not None:
        if wa.get("stale"):
            wa_reason = "登录过期" if wa.get("status") == "auth_expired" else "采失败"
            wa_fans_str = f"{wa_fans} 粉(沿用·{wa_reason})"
        else:
            wa_fans_str = f"{wa_fans} 粉"
    else:
        wa_fans_str = "登录过期" if wa.get("status") == "auth_expired" else "- 粉"
    da_fans = da.get("fans")
    if da_fans is not None:
        da_fans_str = f"{da_fans} 粉(沿用·采失败)" if da.get("stale") else f"{da_fans} 粉"
    else:
        da_fans_str = "采失败" if da.get("status") else "- 粉"
    ba_fans = ba.get("fans")
    if ba_fans is not None:
        raw_b = ba.get("raw_fans")
        off_b = ba.get("fans_offset") or 0
        ba_fans_str = f"{ba_fans} 粉(从0起算,实号{raw_b})" if off_b and raw_b is not None else f"{ba_fans} 粉"
    else:
        ba_fans_str = "登录过期" if ba.get("status") == "auth_expired" else "- 粉"
    lines = [
        "<!-- AUTO-DEEP-ANALYTICS:START -->",
        f"## 五、四端深度诊断快照（自动生成 · {analysis['collected_at']} · `{analysis['mode']}` · 近{window_days}天活跃）",
        "",
        f"> **账号大盘**：抖音 **{da_fans_str}**（正片 {da.get('works_count', '-')}）｜视频号 **{wa_fans_str}**（最新通知：{wa.get('latest_notice') or '无'}）｜小红书 **{xa.get('fans', '-')} 粉**（近7日+{xa.get('rise_fans_7d', '-')}/取关{xa.get('leave_fans_7d', '-')}，主页访客 {xa.get('home_views_7d', '-')} [{xa.get('home_views_summary', '-')}]，活跃铁粉：{', '.join(xa.get('active_fans_top') or ['暂无'])}，30日高峰时段：{', '.join((xa.get('peak_hours_30d') or [])[:3])}）｜B站 **{ba_fans_str}**（有效新稿 {ba.get('works_count', '-')}）。",
        "",
        "| 作品 | 跨端四象限 | 小红书 Δ留存(2s/5s)与最大跌点 | 小红书单/双列拆分(观看占比·互动率) | 商单人群纯度(25-44岁·一线海外·兴趣) | 视频号留存与广义扩散(转发+小红心) | B站实况(播放·3s跳·完播) |",
        "|---|---|---|---|---|---|---|",
    ]

    active_videos = [r for r in analysis["videos"] if not r.get("window_closed")]
    frozen_videos = [r for r in analysis["videos"] if r.get("window_closed")]

    for r in active_videos:
        xr = r.get("xhs") or {}
        wr = r.get("wx") or {}
        tr = xr.get("trend") or {}
        ds = tr.get("deltas") or {}
        if ds:
            d2 = ds.get("2", {})
            d5 = ds.get("5", {})
            tr_cell = f"2s:{d2.get('delta', '-'):+}% / 5s:{d5.get('delta', '-'):+}%（跌点 {tr.get('max_drop_span','-')} -{tr.get('max_drop_pt','-')}%，{tr.get('verdict','')}）"
        else:
            tr_cell = "次日回算中"

        srcs = xr.get("sources") or {}
        sv = srcs.get("视频推荐") or {}
        sh = srcs.get("首页推荐") or {}
        ss = srcs.get("搜索") or {}
        if sv or sh:
            src_bits = []
            if sv:
                src_bits.append(f"视频流{sv.get('view_pct','-')}%·互{sv.get('interaction_rate','-')}%")
            if sh:
                src_bits.append(f"首页{sh.get('view_pct','-')}%·点{sh.get('click_rate','-')}%·互{sh.get('interaction_rate','-')}%")
            if ss and (ss.get("imp_count") or 0) > 0:
                src_bits.append(f"搜索曝{ss.get('imp_count')}")
            src_cell = " / ".join(src_bits)
        else:
            src_cell = "次日回算中"

        pt = xr.get("portrait") or {}
        if pt:
            hits = "、".join(pt.get("core_interest_hits") or ["无科技/职场"])
            pt_cell = f"{pt.get('grade')}（25-44岁{pt.get('age_25_44_pct')}% · 一线海外{pt.get('tier1_overseas_pct')}% · {hits}）"
        else:
            pt_cell = "次日回算中"

        if wr:
            wd = wr.get("detail") or {}
            lr_s = f"max跌@{wd.get('max_lost_sec')}s({wd.get('early_sec')}s留{wd.get('early_retain_pct')}%)" if wd.get("retention_curve") else "留存待回算"
            soc_s = f"社交源{wd.get('social_source_pct')}%" if wd.get("social_source_pct") is not None else ""
            st_s = "[沿用]" if wr.get("stale") else ""
            wx_cell = f"{st_s}扩散**{wr['social_spread_rate_pct']}%**(转{wr['forwards']}+心{wr['recommend_heart']}) · {lr_s} {soc_s}".strip()
        else:
            wx_cell = "—"

        br = r.get("bili") or {}
        if br:
            b_bits = [f"{br['plays']:,}播"]
            if br.get("ctr_pct") is not None:
                b_bits.append(f"点{br['ctr_pct']}%")
            if br.get("exit3s_pct") is not None:
                b_bits.append(f"3s跳{br['exit3s_pct']}%")
            if br.get("completion_rate_pct") is not None:
                b_bits.append(f"完播{br['completion_rate_pct']}%")
            else:
                b_bits.append("T+1待回算")
            bili_cell = " · ".join(b_bits)
        else:
            bili_cell = "—"

        lines.append(f"| **{r['id']}** | {r['quadrant']} | {tr_cell} | {src_cell} | {pt_cell} | {wx_cell} | {bili_cell} |")

    if not active_videos:
        lines.append(f"| （近 {window_days} 天暂无在跑视频） | — | — | — | — | — | — |")
    if frozen_videos:
        frozen_ids = "、".join(r["id"] for r in frozen_videos)
        lines.append("")
        lines.append(f"> 注：每期视频仅统计 {window_days} 天，已满期封账停更（定格数据保留见上表）：{frozen_ids}。")

    lines.append("<!-- AUTO-DEEP-ANALYTICS:END -->")
    return "\n".join(lines)


def build_production_directive(analysis: Dict[str, Any]) -> str:
    """将最新三端深度分析直接翻译成给车间3(写稿)/车间4(剪辑发布)读取的极简活指令（≤20行）"""
    acc = analysis["account_summary"]
    xa = acc.get("xhs") or {}
    acc_diag = xa.get("acc_diag") or {}
    vids = analysis.get("videos") or []
    all_mature = [v for v in vids if (v.get("age_hours") or 0) >= 18]
    active_mature = [v for v in all_mature if not v.get("window_closed")]
    mature = active_mature if active_mature else all_mature[-5:]

    # 1. 最大单秒流失靶点汇总
    xhs_drops = [
        f"{v['id']}:{v['xhs']['trend']['max_drop_span']}(-{v['xhs']['trend']['max_drop_pt']}%)"
        for v in mature
        if (v.get("xhs") or {}).get("trend", {}).get("max_drop_span")
    ]
    wx_drops = [
        f"{v['id']}:0→{v['wx']['detail']['max_lost_sec']}s"
        for v in mature
        if (v.get("wx") or {}).get("detail", {}).get("max_lost_sec") is not None
    ]

    # 2. 人群画像观测（2026-12-23 起目标切换为做大流量、做大涨粉，仅作数据参考、不再触发禁排红灯）
    active_ports = [v for v in vids if not v.get("window_closed") and (v.get("xhs") or {}).get("portrait")]
    all_ports = [v for v in vids if (v.get("xhs") or {}).get("portrait")]
    port_vids = active_ports if len(active_ports) >= 3 else all_ports
    recent_ports = port_vids[-3:]
    port_summary = "、".join(
        f"{v['id']}({v['xhs']['portrait'].get('grade', '待算')})" for v in recent_ports
    ) if recent_ports else "样本积累中"
    purity_line = (
        f"🟢 **当前目标：做大流量、做大涨粉（2026-12-23 放宽）** → 除 AIGC（生图/生视频）外不限 AI 领域，"
        f"暂不以科技人群纯度／商单人群作为选题限制红灯（近{len(recent_ports)}条画像仅作参考：{port_summary}）。"
    )

    # 3. 账号漏斗最弱环节
    weak_line = "保持现有主页与内容节奏。"
    hv = acc_diag.get("homeView") or {}
    if hv.get("display") == "有待提升" or (hv.get("count") is not None and hv.get("count", 999) < 80):
        weak_line = (
            f"主页访客是当前唯一短板（7日仅 {hv.get('count','-')}，{hv.get('summary','-')}；其余观看/互动/发布均超 99%）"
            "→ **口播收口自然带关注或主页引导**（视频不写正文、不发首评），先不折腾改简介。"
        )

    # 4. 黄金发布窗口
    peaks = xa.get("peak_hours_30d") or []
    peak_str = "、".join(peaks[:3]) if peaks else "16-17点"
    pub_line = f"小红书 30 日观看高峰 `{peak_str}` → **主发窗口锁在 16:00 左右**（同步踩中抖音 16:30 前窗口）。"

    # 5. 双列封面与高胜率对照
    low_ctr = [
        f"{v['id']}({v['xhs']['ctr_pct']}%)"
        for v in mature
        if (v.get("xhs") or {}).get("ctr_pct") is not None and v["xhs"]["ctr_pct"] < 3.5
    ]
    ctr_note = (
        f"近批低点击预警：{', '.join(low_ctr)}（<3.5%红线）；首页双列进来互动率高达 19%–36%，**封面谜面与标题搜索词不得降格**。"
        if low_ctr
        else "近期封面点击率达标，继续保持纯谜面封面＋标题和话题自然埋具体工具/痛点搜索词。"
    )

    best_ref = [
        f"{v['id']}({v['title']}，Δ5s:{v['xhs']['trend']['deltas']['5']['delta']:+}%，互{v['xhs']['interaction_rate_pct']}%)"
        for v in mature
        if (v.get("xhs") or {}).get("trend", {}).get("deltas", {}).get("5", {}).get("delta", -99) >= 0
    ]

    lines = [
        "---",
        f"updated: {analysis['date']}",
        "type: 生产指令",
        "project: AI自媒体",
        "generated_by: collectors/analyze_metrics.py",
        "---",
        "",
        f"# 当前生效生产指令（自动生成 · {analysis['collected_at']}）",
        "",
        "> **触发口**：`写口播稿`、`写商单脚本`、`剪视频` 开工前必读本页。每日跑 `update_metrics.sh` 自动刷新，禁止手工长篇堆砌。",
        "",
        f"1. **选题与人群红线**：{purity_line}",
        f"2. **剪辑前 2 秒手术靶点**：小红书最大单秒流失 `{', '.join(xhs_drops) or '积累中'}`；视频号最大流失 `{', '.join(wx_drops) or '积累中'}` → **0–2 秒禁止静止打字干撑**，强制切真实软件界面／成品对比／背后巨字＋第一句钩子（同步满足抖音原创形态门槛）。",
        f"3. **封面与搜索双轨**：{ctr_note}",
        f"4. **涨粉转化补短板**：{weak_line}",
        f"5. **发布窗口与跨端主裁判**：{pub_line}跨端重要性排序（2026-12-28 拍板）为 **抖音 > 视频号 > 小红书 > B站**；决策以**流量、留存与涨粉效率**为主（抖音优先冲推荐流与完播，视频号吃广义社交扩散红利，小红书同步冲千粉开蒲公英，B站镜像攒粉），静态字卡停发抖音、录屏口播保持四端直发（抖音/视频号/小红书/B站）。",
    ]
    if best_ref:
        lines.append(f"6. **当前已跑赢同类标杆**：{'；'.join(best_ref)}。")
    return "\n".join(lines) + "\n"


def update_ledger_file(ledger_path: Path, analysis: Dict[str, Any]) -> None:
    if not ledger_path.exists():
        return
    text = ledger_path.read_text(encoding="utf-8")
    today = analysis["date"]
    collected_short = analysis["collected_at"][5:16]  # MM-DD HH:MM

    # 1. 更新 frontmatter updated
    text = re.sub(r"(?m)^updated:\s*\d{4}-\d{2}-\d{2}$", f"updated: {today}", text, count=1)

    # 2. 精准刷新主表每一行视频的「真实数据」列（第 8 列，保留 1-7 列及第 9 列手写复盘不动）；缺失行自动补入表尾
    lines = text.splitlines()
    rep_map = {r["id"]: r for r in analysis["videos"]}
    seen_in_tbl = set()
    in_sec2 = False
    last_sec2_tbl_idx: Optional[int] = None
    new_lines: List[str] = []
    for line in lines:
        if line.startswith("## 二、"):
            in_sec2 = True
        elif line.startswith("## ") and in_sec2:
            in_sec2 = False
        m = re.match(r"^\|\s*\*\*(视频\d+)\*\*\s*\|", line)
        if m and m.group(1) in rep_map:
            vid = m.group(1)
            seen_in_tbl.add(vid)
            rep = rep_map[vid]
            cols = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cols) >= 9:
                # 若视频4原本日期为「待发」，自动改为发布日期 MM-DD
                if cols[1] == "待发" and rep.get("publish_date"):
                    cols[1] = rep["publish_date"][5:]
                # 超过 7 天统计窗口且已有历史定格数据的视频冻结不覆写
                if rep.get("window_closed") and cols[7] not in ("", "—", "待回填", "待次日回填", "待下次采集回填"):
                    pass
                else:
                    new_real = format_ledger_real_data_cell(rep, collected_short, analysis["mode"])
                    if new_real != "待回填":
                        cols[7] = new_real
                line = "| " + " | ".join(cols) + " |"
        new_lines.append(line)
        if in_sec2 and line.strip().startswith("|"):
            last_sec2_tbl_idx = len(new_lines) - 1

    if last_sec2_tbl_idx is not None:
        missing_rows = []
        for rep in analysis["videos"]:
            vid = rep.get("id")
            if not vid or vid in seen_in_tbl:
                continue
            mm_dd = str(rep.get("publish_date") or "")[5:] or "待填"
            tpl = str(rep.get("template") or "待标注")
            bm = str(rep.get("benchmark") or "")
            tpl_cell = f"{tpl} / {bm}" if bm and bm != "待标注" else tpl
            safe_title = str(rep.get("title") or "").replace("|", "｜")
            real_cell = format_ledger_real_data_cell(rep, collected_short, analysis["mode"])
            if real_cell == "待回填":
                real_cell = "待下次采集回填"
            missing_rows.append(f"| **{vid}** | {mm_dd} | {tpl_cell} | 视频 | {safe_title} | — | — | {real_cell} | — |")
        if missing_rows:
            for offset, row_txt in enumerate(missing_rows, start=1):
                new_lines.insert(last_sec2_tbl_idx + offset, row_txt)
    text = "\n".join(new_lines)

    # 3. 插入或替换自动生成的第五章深度诊断快照块
    panel = build_deep_panel_markdown(analysis)
    if "<!-- AUTO-DEEP-ANALYTICS:START -->" in text:
        text = re.sub(
            r"<!-- AUTO-DEEP-ANALYTICS:START -->.*?<!-- AUTO-DEEP-ANALYTICS:END -->",
            lambda _m: panel,
            text,
            flags=re.S,
        )
    else:
        text = text.rstrip() + "\n\n---\n\n" + panel + "\n"

    tmp_ledger = ledger_path.with_suffix(".md.tmp")
    tmp_ledger.write_text(text + ("\n" if not text.endswith("\n") else ""), encoding="utf-8")
    tmp_ledger.replace(ledger_path)


def print_daily_brief(analysis: Dict[str, Any]) -> None:
    acc = analysis["account_summary"]
    xa = acc.get("xhs") or {}
    wa = acc.get("wx") or {}
    da = acc.get("dy") or {}
    ba = acc.get("bili") or {}
    mode_cn = "完整T+1+实时全量" if analysis["mode"] == "full" else "早间轻量实时（T+1深度待10:05后补齐）"
    print("\n================ 今日开工数据简报 ================")
    print(f"时间：{analysis['collected_at']}｜模式：{mode_cn}")
    print(
        f"大盘：小红书 {xa.get('fans','-')}{'粉(旧)' if xa.get('stale') else '粉'}(7日+{xa.get('rise_fans_7d','-')}, 主页访客{xa.get('home_views_7d','-')}[{xa.get('home_views_summary','-')}])"
        f" ｜ 视频号 {wa.get('fans','-')}{'粉(旧)' if wa.get('stale') else '粉'} ｜ 抖音 {da.get('fans','-')}{'粉(旧)' if da.get('stale') else '粉'} ｜ B站 {ba.get('fans','-')}{'粉(旧)' if ba.get('stale') else '粉'}"
    )
    if analysis["alerts"]:
        print("红灯/提醒：")
        for a in analysis["alerts"]:
            print(f"  ! {a}")
    else:
        print("风控闸门：四端无新增限流或违规异常")

    window_days = int(analysis.get("active_window_days") or 7)
    active_videos = [r for r in analysis["videos"] if not r.get("window_closed")]
    frozen_videos = [r for r in analysis["videos"] if r.get("window_closed")]
    print(f"活跃作品跨端诊断（单期统计上限 {window_days} 天）：")
    for r in active_videos:
        xr = r.get("xhs") or {}
        wr = r.get("wx") or {}
        br = r.get("bili") or {}
        age = f"{int(round(r['age_hours']))}h" if r.get("age_hours") is not None else "实时"
        x_s = (
            f"小红书 {xr['views']:,}观"
            + (f"(+{xr['delta_views']})" if xr.get("delta_views") not in (None, 0) else "")
            + (f" 点{xr['ctr_pct']}%" if xr.get("ctr_pct") is not None else "")
            + f" {xr['likes']}赞/{xr['favs']}藏"
            + (f" 互{xr['interaction_rate_pct']}%(超{int(xr['interaction_beat_pct'])}%)" if xr.get("interaction_rate_pct") and xr.get("interaction_beat_pct") else "")
        ) if xr else "小红书—"
        d5 = (xr.get("trend") or {}).get("deltas", {}).get("5", {}).get("delta")
        d_s = f" Δ5s:{d5:+}%" if d5 is not None else ""
        pt_g = (xr.get("portrait") or {}).get("grade")
        pt_s = f" [{pt_g}]" if pt_g else ""
        w_s = (
            f"视频号 {wr['plays']:,}播 扩散{wr['social_spread_rate_pct']}%(转{wr['forwards']}+心{wr['recommend_heart']})"
        ) if wr else "视频号—"
        b_s = (
            f"B站 {br['plays']:,}播"
            + (f" 3s跳{br['exit3s_pct']}%" if br.get("exit3s_pct") is not None else "")
            + (f" 完播{br['completion_rate_pct']}%" if br.get("completion_rate_pct") is not None else "")
        ) if br else "B站—"
        print(f"  - {r['id']}({age})｜{r['quadrant']}：{x_s}{d_s}{pt_s} ｜ {w_s} ｜ {b_s}")
    if frozen_videos:
        print(f"已满{window_days}天封账停更：{', '.join(r['id'] for r in frozen_videos)}")
    print("==================================================\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--registry", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--snapshot-dir", required=True)
    args = ap.parse_args()

    snap_path = Path(args.snapshot)
    reg_path = Path(args.registry)
    ledger_path = Path(args.ledger)
    snap_dir = Path(args.snapshot_dir)
    mdir = snap_dir.parent

    snapshot = metrics_store.load_json_auto(snap_path)

    # 找上一份不同日期的快照算增量（同时兼容 .json.gz 与旧 .json）
    prev_snapshot = None
    all_snaps = metrics_store.list_raw_snapshots(snap_dir, exclude=snap_path)
    if all_snaps:
        try:
            prev_snapshot = metrics_store.load_json_auto(all_snaps[0])
        except Exception:
            prev_snapshot = None

    base_name = snap_path.name[:-8] if snap_path.name.endswith(".json.gz") else snap_path.stem
    analysis_out = snap_path.with_name(f"{base_name}.analysis.json")
    prev_analysis = None
    all_analyses = metrics_store.list_analysis_files(snap_dir, exclude=analysis_out)
    if all_analyses:
        try:
            raw_prev_ana = metrics_store.load_json_auto(all_analyses[0])
            prev_analysis = metrics_store.hydrate_analysis(mdir, raw_prev_ana)
        except Exception:
            prev_analysis = None

    same_day_analysis = None
    if analysis_out.is_file():
        try:
            raw_cur_ana = metrics_store.load_json_auto(analysis_out)
            same_day_analysis = metrics_store.hydrate_analysis(mdir, raw_cur_ana)
        except Exception:
            same_day_analysis = None

    with registry_lock(reg_path):
        registry = json.loads(reg_path.read_text(encoding="utf-8")) if reg_path.exists() else {"schema_version": 1, "videos": []}
        registry, reg_changed = bind_and_update_registry(snapshot, registry)
        if reg_changed:
            save_registry_atomic(reg_path, registry)

    analysis = analyze_all(snapshot, prev_snapshot, registry, prev_analysis, fallback_analysis=same_day_analysis)
    raw_bytes = len(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    gz_bytes = snap_path.stat().st_size if snap_path.is_file() else 0
    raw_sha = ""
    if snap_path.is_file():
        import hashlib
        raw_sha = hashlib.sha256(snap_path.read_bytes()).hexdigest()
    raw_info = {
        "raw_file": str(snap_path.relative_to(mdir)) if snap_path.is_relative_to(mdir) else snap_path.name,
        "raw_bytes": raw_bytes,
        "gz_bytes": gz_bytes,
        "sha256": raw_sha,
    }
    metrics_store.persist_daily_run(
        mdir,
        analysis,
        raw_path=snap_path,
        analysis_path=analysis_out,
        registry=registry,
        raw_info=raw_info,
        raw_snapshot=snapshot,
    )

    update_ledger_file(ledger_path, analysis)
    directive_path = ledger_path.parent / "当前生产指令.md"
    tmp_dir = directive_path.with_suffix(".md.tmp")
    tmp_dir.write_text(build_production_directive(analysis), encoding="utf-8")
    tmp_dir.replace(directive_path)
    try:
        import growth_loop
        gl_res = growth_loop.sync_all(ledger_path.parent)
        print(f"已同步涨粉闭环: format_updated={gl_res['ledger_format_updated']} wb={gl_res['wb_outcomes']} picks={gl_res['idle_ai_total']}")
    except Exception as exc:
        print(f"[警告] growth_loop 同步跳过: {exc}", file=sys.stderr)
    print_daily_brief(analysis)


if __name__ == "__main__":
    main()
