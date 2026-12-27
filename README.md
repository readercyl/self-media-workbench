# SelfMediaWorkbench（自媒体工作台）

本地优先、零打包构建的多平台自媒体工作台：**对标库 → 选题策划（初筛/拆解/成片对照）→ 作品审批（含四端定时发布）→ 作品数据（5 层诊断）**，附带可插拔 AI 引擎与首次启动配置向导。

- **轻量依赖**：后端仅需 Python 3.9+（标准库 + `Pillow` + `numpy`），前端原生 JS 零构建，Node 脚本零 npm 第三方包。
- **数据主权与单库存储**：业务工作区与代码彻底分离，全部内容表与多平台时序表统一保存在 `<workspace>/数据/workbench.db`（SQLite WAL 模式），并自动保留可读 JSON 备份便于 Git diff 与迁移恢复。
- **开源协议**：[MIT](LICENSE)

## 5 分钟快速启动（推荐先跑 `--demo`）

```bash
git clone https://github.com/readercyl/self-media-workbench.git
cd self-media-workbench
pip install -r requirements.txt

# 一键环境自检
python3 start.py doctor

# 启动内置脱敏演示工作区（零配置即看）
python3 start.py --demo
```

启动后访问 `http://127.0.0.1:18520`。空库首次打开会自动弹出 **3 步配置向导**（品牌账号 → AI 引擎 → 可选模块），无需手改 JSON。

正式使用时指定独立业务目录（推荐与代码仓分离）：

```bash
python3 start.py --workspace ~/my-media-workspace --port 18520
```

## 功能分级矩阵（如实标注环境边界）

| 能力 | 零依赖（全平台克隆即用） | 可选增强 |
|---|---|---|
| 大屏看板 / 对标库 / 选题库 / 作品审批 / 作品数据 | ✅ 直接可用 | — |
| 演示数据与首次配置向导 | ✅ `start.py --demo` | — |
| 对标素材入库 | ✅ 手动 / 文本导入 | 联动已开源 [ClipDock](https://github.com/readercyl/ClipDock) 浏览器扩展（小红书/抖音） |
| AI 辅助（选题分析 / 复刻卡 / 简报） | ✅ `none` 离线规则模式 | `openai_compat`（DeepSeek / Ollama / OpenAI，见 `.env.example`）或本机 `CodeBuddy CLI` / `Codex` |
| 视频 0–3s 切片与黄金三帧 | — | 安装 `ffmpeg` / `ffprobe` |
| 四端自动数据采集与定时发布预填 | 复制发布包手动发 / 快照回填 | **macOS + `ego lite`（`ego-browser`）**，需自备登录态 |
| 商单引擎 / Get笔记 / 飞书拉素材 / TikHub | 默认关闭 | 首次向导或设置中按需开启（TikHub 默认硬锁防误扣费） |

> 说明：自动数据采集（`collectors/update_metrics.sh`）与四端网页定时发布（`app/publish_prefill.mjs`）当前仅验证于 **macOS + `ego lite`** 环境，且遵循「复用已有登录态、不关用户标签页、校验全过才提定时、严禁立即发布」护栏。

## 目录结构

```text
self-media-workbench/
├── app/                # 后端（Python）+ static/（零构建前端）
├── collectors/         # 多平台采集、公共契约层（collector_contract.mjs）、5层诊断与统一存储脚本
├── skills/             # 去个人化配套 Skill 模板（metrics-updater、scheduled-publish）
├── examples/           # 脱敏演示工作区与 config.example.json
├── templates/          # 可选常驻服务模板（macOS launchd / Linux systemd）
├── tests/              # 自动化回归测试
├── start.py            # 一键启动器与环境自检
├── .env.example        # 环境变量模板（OpenAI 兼容 API、路径覆盖、可选工具）
└── .github/workflows/  # CI：语法检查、单测与个人路径/敏感词扫描
```

## 常用配置（`.env`）

复制 `.env.example` 为 `.env` 后按需填写：

- **通用 OpenAI 兼容接口**（如 DeepSeek / Ollama / OpenAI）：填写 `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_MODEL`，并在设置中将 AI 引擎切换为 `openai_compat`。
- **代码与数据分离**：支持 `WORKBENCH_WORKSPACE`、`METRICS_DATA_DIR`、`WORKBENCH_GLOSSARY_PATH`、`WORKBENCH_VOICE_GUIDE` 显式指向外部目录。
- **Git 自动备份**：默认关闭（`WORKBENCH_GIT_SYNC=0`），仅在你自行绑定独立私有业务数据仓时才开启，程序会拒绝把业务数据提交进代码仓。

## 配套 Skill（可选）

- [`skills/metrics-updater/`](skills/metrics-updater/SKILL.md)：多平台后台数据更新、诊断刷新与已发布归档流程。
- [`skills/scheduled-publish/`](skills/scheduled-publish/SKILL.md)：四端网页定时发布预填、安全护栏与到点自动归档流程。

## 开发校验

```bash
python3 -m py_compile start.py app/*.py collectors/*.py tests/*.py
npm run check
bash -n collectors/update_metrics.sh collectors/build_wx_consent_helper.sh
python3 -m unittest discover -s tests -v
npm test
```

## License

[MIT License](LICENSE)
