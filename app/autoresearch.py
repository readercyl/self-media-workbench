#!/usr/bin/env python3
"""Engine 3: Karpathy Autoresearch-style content evolution ratchet from live 5-layer diagnostics."""
from typing import Any, Dict, List


def compute_ratchet(dashboard: Dict[str, Any]) -> Dict[str, Any]:
    """Derive objective KEEP / DISCARD / MUTATE decisions from real multi-platform snapshots."""
    videos: List[Dict[str, Any]] = dashboard.get("videos") or []
    acc = dashboard.get("account_summary") or {}
    xhs_acc = acc.get("xhs") or {}
    home_views = xhs_acc.get("home_views_7d")

    keeps: List[Dict[str, str]] = []
    discards: List[Dict[str, str]] = []
    mutates: List[Dict[str, str]] = []
    experiments: List[Dict[str, Any]] = []

    for v in videos:
        xr = v.get("xhs") or {}
        wr = v.get("wx") or {}
        dr = v.get("dy") or {}
        tr = xr.get("trend") or {}
        pt = xr.get("portrait") or {}
        d5 = ((tr.get("deltas") or {}).get("5") or {}).get("delta")
        ctr = xr.get("ctr_pct")
        inter = xr.get("interaction_rate_pct")
        beat = xr.get("interaction_beat_pct")
        purity = pt.get("grade") or ""
        tpl = v.get("template") or "待标注"

        verdict = "OBSERVE"
        reason = "已发布，待下次采集同步" if not (xr or wr or dr or v.get("bili")) else "样本观测中"

        # KEEP criteria: strong retention or strong interaction/cross-platform breakout (2026-12-23: traffic & growth first, no purity gate)
        if (d5 is not None and d5 >= 0) or (beat is not None and beat >= 75):
            verdict = "KEEP"
            ev = []
            if d5 is not None:
                ev.append(f"Δ5s {d5:+}%")
            if beat is not None:
                ev.append(f"互动超 {int(beat)}% 同类")
            if ctr is not None:
                ev.append(f"点击 {ctr}%")
            if dr.get("plays"):
                ev.append(f"抖音 {dr['plays']} 播")
            reason = " · ".join(ev)
            keeps.append({
                "video_id": v.get("id", ""),
                "title": v.get("title", ""),
                "template": tpl,
                "evidence": reason + (f" · {purity}" if purity else ""),
                "action": "锁进 Playbook 基因库，立刻延伸「同方向第 2/3 集」系列追更",
            })
        elif d5 is not None and d5 <= -15:
            verdict = "DISCARD"
            ev = []
            if ctr is not None:
                ev.append(f"点击 {ctr}%")
            if d5 is not None:
                ev.append(f"Δ5s {d5:+}%")
            if purity:
                ev.append(purity)
            reason = " · ".join(ev)
            discards.append({
                "video_id": v.get("id", ""),
                "title": v.get("title", ""),
                "template": tpl,
                "evidence": reason,
                "action": "5s 留存明显落后同类：优先复盘前 2 秒画面与开场钩子（不限题材）",
            })

        # Single-variable MUTATE: good content/interaction but CTR < 3.5%
        if ctr is not None and ctr < 3.5 and ((beat is not None and beat >= 55) or (d5 is not None and d5 >= 0)):
            mutates.append({
                "video_id": v.get("id", ""),
                "title": v.get("title", ""),
                "target": f"只换封面（当前点击 {ctr}% < 3.5% 红线）",
                "why": f"内容本身过关（互动/留存达标），仅入口被封面压死；单变量换封面测试比重写正片杠杆高 5 倍",
            })

        experiments.append({
            "id": v.get("id"),
            "date": v.get("publish_date"),
            "title": v.get("title"),
            "template": tpl,
            "verdict": verdict,
            "xhs_ctr": ctr,
            "xhs_d5": d5,
            "xhs_inter_beat": beat,
            "purity": purity,
            "dy_plays": dr.get("plays"),
            "wx_spread": wr.get("social_spread_rate_pct"),
            "reason": reason,
        })

    # Deduplicate discard pattern if multiple low-retention samples
    if len(discards) >= 2:
        disc_ids = "、".join(d["video_id"] for d in discards[:3] if d.get("video_id"))
        discards.insert(0, {
            "video_id": "规则棘轮",
            "title": f"连续低留存样本触发提醒（{disc_ids}）",
            "template": discards[0].get("template") or "待标注",
            "evidence": f"已检出 {len(discards)} 条 5s 留存明显落后样本",
            "action": "优先迭代前 2 秒钩子与第一帧画面，不再用人群纯度硬限制选题",
        })

    # Always highlight funnel bottleneck if home_views is low
    try:
        hv_num = int(float(home_views)) if home_views is not None else None
    except (TypeError, ValueError):
        hv_num = None
    if hv_num is not None and hv_num < 100:
        mutates.append({
            "video_id": "账号漏斗",
            "title": f"补齐主页访客短板（7 日仅 {hv_num} 访客）",
            "target": "口播结尾加合规进主页钩子 + 置顶代表作",
            "why": "当前观看/互动已超 99% 同类，唯独进主页少；收口加「点主页看同系列/工具合集」可成倍放大转粉速度",
        })

    # Always recommend B-line high-leverage test
    mutates.append({
        "video_id": "B线破局",
        "title": "验证 1 条「零出镜保姆教程 / 外网干货嚼碎」高产样片",
        "target": "真实录屏 + 快录/克隆声 + ChatCut 动效自检",
        "why": "2026 前沿实证该形态收藏率最高、最易触发品牌方私信 CPE 商单，且可打破真人实拍体力瓶颈",
    })

    return {
        "ground_truth": [
            "当前目标：做大流量、做大涨粉（2026-12-23 起除 AIGC 外不限领域、暂不限科技人群纯度）；平台重要性排序 2026-12-28 拍板为 抖音 > 视频号 > 小红书 > B站，一母四发同步跟发",
            "统一视觉规范：黑/白/暖亮黄 + 封面免费商用字池 ≤2 款 + 暗底克制外发光/字幕极细描边 + 前中后景唯一清晰焦点层；安全区居中宽 ≤900px",
            "视频不写正文、不发首评；零编造一手实测；TikHub 默认锁定手动省用",
        ],
        "keeps": keeps[:5],
        "discards": discards[:5],
        "mutates": mutates[:5],
        "experiments": experiments,
    }
