---
name: metrics-updater
description: 为 SelfMediaWorkbench 执行小红书、抖音、微信视频号与 B站四端后台只读数据采集、5 层诊断分析、台账刷新与已发布归档。用于「更新自媒体数据」「刷新四端数据」「某视频已发布」；默认调用仓内 collectors/update_metrics.sh，严禁采集评论正文与弹幕正文。
metadata:
  version: "1.0.0"
---

# 更新自媒体数据（通用模板）

配合 SelfMediaWorkbench 使用，将四端后台数据采集、5 层诊断刷新与发布归档收口为统一命令。日常定时采集（如每日 `10:10 / 22:10`）由工作台内置调度器触发，本 Skill 供对话直呼或排障复用。

## 前置条件

- **macOS + `ego lite`（`ego-browser`）**：已在浏览器指定 Profile 中登录对应创作者后台。
- 若未使用 `ego lite` 或处于非 macOS 环境，请跳过自动采集，直接用 `数据与复盘/` 快照或手动台账回填。

## 一、先分场景

| 意图 | 执行动作 | 禁止动作 |
|---|---|---|
| **更新数据**（刷新/查看最新四端数据） | 跑采集与分析 → 核验快照与台账 → 输出变化简报 | 严禁采评论/弹幕正文；严禁关闭或抢占用户已有浏览器标签页 |
| **仅回报新作品已发布** | 期夹移入 `已发布/` → 登记 `video_registry.json` 与台账 | 严禁刚发布就临时拉数据（等下次定时自动绑定 ID） |

## 二、标准执行命令

```bash
/bin/bash <REPO_ROOT>/collectors/update_metrics.sh \
  --data-dir <WORKSPACE>/数据与复盘 \
  --project-dir <WORKSPACE> \
  --workbench-data-dir <WORKSPACE>/data \
  --prediction-script <REPO_ROOT>/app/prediction.py \
  --mode full
```

常用参数：
- `--mode full`：全量深度采集（建议 10:05 后使用）
- `--mode morning`：早间轻量实时采集（不会覆盖同日已有的 full 快照）
- `--only wechat_channels`：定向重采单个平台（保留其余平台当日数据）
- `--skip-collect`：复用最新快照重算 5 层诊断与台账
- `--git-sync`：仅当你为业务数据配置了独立私有 Git 仓库时显式开启（默认关闭）

## 三、写后核验与简报口径

1. 检查 `<WORKSPACE>/数据与复盘/snapshots/<YYYY-MM-DD>.json.gz` 与 `metrics.db` 中各平台状态是否完整，避免偶发空数据污染。
2. 确认 `实验批台账.md` 与 `当前生产指令.md` 已刷新。
3. 简报优先汇报**较上次/较前日变化**、异常/掉登录提示与下一步观察节点；没有变化的指标合并略写。

## 四、视频号快捷续登（可选，仅 macOS）

`collectors/WxConsentHelper.swift` 可通过 `collectors/build_wx_consent_helper.sh` 按需在本地编译为窄权限辅助工具，仅在用户授权并解锁屏幕时协助点击微信快捷登录授权小窗。未编译或未授权时，跳过视频号并照常完成其余平台入账。
