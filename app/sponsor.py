#!/usr/bin/env python3
"""Engine 4: Dual-track sponsorship accelerator (Brief parser + Client report generator + Pricing)."""
import re
from typing import Any, Dict, List


SAMPLE_BRIEF = """【合作产品】某 AI 办公电脑端「工作模式」功能推广（小红书 CPE 效果单）
【核心卖点】1. 一句话自动读本地文件夹整理周报和资料；2. 支持一键生成 PPT/Word 原生文件；3. 支持多模型切换免费试用。
【硬性要求】只展示电脑端工作模式，不得点名拉踩其他竞品，演示数据必须与界面一致，严禁说「永久免费」，需保留自然口播实测感。
【结算方式】按点赞 1 元 + 收藏 1 元叠加结算，封顶 5,000 元；单条破 500 赞额外奖 500 元，破 1,000 赞额外奖 1,000 元；发布满 14 天结算。"""


def analyze_brief(brief_text: str) -> Dict[str, Any]:
    """Deterministic structured decomposition of a brand Brief into redlines, questions, and script skeleton."""
    text = str(brief_text or "").strip()
    if not text:
        raise ValueError("请先粘贴品牌方的合作 Brief 或私信要求")

    # Detect pricing mode
    is_cpe = bool(re.search(r"CPE|按赞|点赞\s*\d+\s*元|收藏\s*\d+\s*元|按效果|封顶", text, re.I))
    is_pgy = bool(re.search(r"蒲公英|报备|水上", text, re.I))

    # Extract redlines / prohibitions
    redlines: List[str] = []
    for pat, label in [
        (r"不得|禁止|严禁|不能|不要|忌", "原文禁讲/红线条款"),
    ]:
        for seg in re.split(r"[。；;\n]+", text):
            if re.search(pat, seg):
                clean = seg.strip()
                if clean and clean not in redlines:
                    redlines.append(clean[:120])
    if not redlines:
        redlines.append("未写明禁讲词：务必确认是否禁提竞品、禁说绝对化词（最/第一/永久免费）及画面去水印要求")

    # Extract selling points
    selling_points: List[str] = []
    for seg in re.split(r"[。；;\n]+", text):
        if re.search(r"卖点|功能|支持|一键|自动|免费|优势|亮点|核心", seg) and not re.search(r"严禁|不得|禁止", seg):
            s = seg.strip()
            if len(s) >= 8 and s not in selling_points:
                selling_points.append(s[:120])

    # Mandatory questions to ask PR before signing
    must_ask = [
        "1. 【合规报备】本单是否走小红书蒲公英报备/挂「合作」标识？如果不报备软广，平台判违规营销或限流的风险由谁承担？",
        "2. 【审稿边界】交稿前需要几轮审稿（脚本审 / 粗剪审 / 成片审）？修改轮次上限几次，定稿后多久内确认发布？",
        "3. 【结算与风控】" + ("CPE 计价是否同时算赞+藏？封顶金额、阶梯激励怎么核对截图？满多少天打款、需不需要开票？" if is_cpe else "付款节点（预付/发后几天结）、是否含税、对公个体户还是个人结算？"),
        "4. 【内容权限】是否要求置顶/保留多少天不删？能否同步一母多发到抖音/视频号/B站（或需另加跨端打包费）？",
        "5. 【真实素材】品牌方能否提供免费 Pro 体验账号/算力额度，确保录屏演示 100% 为本人亲测真实界面？",
    ]

    # Script skeleton (outcome-first structure)
    skeleton = [
        {"sec": "0–3s", "part": "成果前置钩子", "guide": "绝不从「打开软件」讲起！首帧直接甩出用该工具跑出来的最终成品对比（如「3 小时手工活 → 一句话 3 分钟出文件」），零废话抓停。"},
        {"sec": "3–12s", "part": "真实痛点共鸣", "guide": "用 1 句大白话吐槽日常办公/使用工具时的真实卡点，自然引出「我拿这个工具按真实任务跑了一遍」。"},
        {"sec": "12–55s", "part": "3 步真录屏实操（占位符）", "guide": "【待实测补填真实录屏与耗时】只演最能体现产品价值的 2–3 个关键动作，把抽象功能翻成肉眼可见的结果变化，绝不念说明书按钮。"},
        {"sec": "55–70s", "part": "诚实边界 + 合规收口", "guide": "补 1 句真实使用条件/边界（极度拉高活人可信度），收口自然引导收藏与进主页看同系列实测。"},
    ]

    return {
        "mode": "CPE 效果单（不卡粉丝门槛）" if is_cpe else ("蒲公英报备单" if is_pgy else "常规品牌合作单"),
        "selling_points": selling_points[:6],
        "redlines": redlines[:6],
        "must_ask": must_ask,
        "skeleton": skeleton,
    }


def build_client_report(dashboard: Dict[str, Any], video_id: str = "") -> Dict[str, Any]:
    """Generate a brand-ready proof-of-performance card from real 5-layer diagnostics."""
    videos = dashboard.get("videos") or []
    if not videos:
        return {"available": False, "message": "暂无已发布作品诊断数据"}
    v = next((x for x in videos if x.get("id") == video_id), None) if video_id else None
    if not v:
        # Pick highest purity or newest video with strong metrics
        v = next((x for x in videos if "高纯" in ((x.get("xhs") or {}).get("portrait") or {}).get("grade", "")), videos[0])

    xr = v.get("xhs") or {}
    wr = v.get("wx") or {}
    dr = v.get("dy") or {}
    br = v.get("bili") or {}
    pt = xr.get("portrait") or {}
    tr = xr.get("trend") or {}
    d5 = ((tr.get("deltas") or {}).get("5") or {}).get("delta")

    total_views = int(xr.get("views") or 0) + int(wr.get("plays") or 0) + int(dr.get("plays") or 0) + int(br.get("plays") or 0)
    total_interact = (
        int(xr.get("likes") or 0) + int(xr.get("favs") or 0) + int(xr.get("comments") or 0) + int(xr.get("shares") or 0)
        + int(wr.get("forwards") or 0) + int(wr.get("thumb_like") or wr.get("likes") or 0) + int(wr.get("recommend_heart") or 0) + int(wr.get("comments") or 0)
        + int(dr.get("likes") or 0) + int(dr.get("favs") or 0) + int(dr.get("comments") or 0) + int(dr.get("shares") or 0)
        + int(br.get("likes") or 0) + int(br.get("favs") or 0) + int(br.get("coins") or 0) + int(br.get("comments") or 0) + int(br.get("shares") or 0)
    )

    highlights = []
    if pt.get("age_25_44_pct") is not None:
        highlights.append(f"核心决策人群（25–44 岁）占比 {pt['age_25_44_pct']}%")
    if pt.get("tier1_overseas_pct") is not None:
        highlights.append(f"北上广深杭＋海外高消费力人群占比 {pt['tier1_overseas_pct']}%")
    if pt.get("core_interest_hits"):
        highlights.append("精准命中高意向兴趣：" + " / ".join(pt["core_interest_hits"]))
    if xr.get("interaction_beat_pct"):
        highlights.append(f"小红书互动率 {xr.get('interaction_rate_pct')}%（超过 {int(xr['interaction_beat_pct'])}% 同类笔记）")
    if d5 is not None and d5 >= 0:
        highlights.append(f"小红书 5 秒留存跑赢同类平均 {d5:+}%")
    if dr.get("plays"):
        rec_pct = dr.get("rec_source_pct")
        if rec_pct is None:
            ps_list = ((dr.get("play_source") or {}).get("play_source")) or []
            hot = next((x.get("value") for x in ps_list if isinstance(x, dict) and x.get("key") == "homepage_hot"), None)
            if isinstance(hot, (int, float)):
                rec_pct = round(hot * 100, 1)
        if rec_pct is not None:
            highlights.append(f"抖音同步分发自然推荐流 {rec_pct}%，累计 {int(dr['plays']):,} 播放（{int(dr.get('likes') or 0)} 赞）")
        else:
            highlights.append(f"抖音同步分发自然破圈，累计 {int(dr['plays']):,} 播放（{int(dr.get('likes') or 0)} 赞）")
    if wr.get("plays"):
        spread = wr.get("social_spread_rate_pct")
        if spread is not None:
            highlights.append(f"视频号广义社交扩散率 {spread}%（{wr['plays']} 播）")
        else:
            highlights.append(f"视频号累计 {wr['plays']} 播")
    if br.get("plays"):
        highlights.append(f"B站同步分发累计 {int(br['plays']):,} 播放（{int(br.get('likes') or 0)} 赞 · {int(br.get('favs') or 0)} 藏 · {int(br.get('coins') or 0)} 币）")

    if not (xr or wr or dr or br):
        highlights.append("作品已发布，待下次采集同步四端实测数据后自动生成结案亮点")

    share_text = (
        f"【作品多端实测数据战报】\n"
        f"作品：{v.get('title')}（发布于 {v.get('publish_date')}）\n"
        f"全端总曝光/播放：{total_views:,}｜总互动：{total_interact}\n"
        + "\n".join(f"• {h}" for h in highlights)
    )

    return {
        "available": True,
        "video_id": v.get("id"),
        "title": v.get("title"),
        "publish_date": v.get("publish_date"),
        "total_views": total_views,
        "total_interact": total_interact,
        "purity_grade": pt.get("grade") or ("待首次采集" if not (xr or wr or dr or br) else "统计中"),
        "age_25_44_pct": pt.get("age_25_44_pct"),
        "tier1_overseas_pct": pt.get("tier1_overseas_pct"),
        "xhs": xr,
        "wx": wr,
        "dy": dr,
        "bili": br,
        "highlights": highlights,
        "share_text": share_text,
    }


def calc_pgy_quote(target_net: float, rebate_pct: float = 30.0) -> Dict[str, Any]:
    net = max(0.0, float(0 if target_net is None else target_net))
    reb = max(0.0, min(60.0, float(30.0 if rebate_pct is None else rebate_pct)))
    denom = max(0.1, 1.0 - 0.10 - reb / 100.0)
    gross = round(net / denom)
    return {
        "target_net": round(net),
        "platform_fee_pct": 10,
        "rebate_pct": reb,
        "suggested_quote": gross,
        "platform_fee": round(gross * 0.10),
        "rebate_amount": round(gross * (reb / 100.0)),
    }
