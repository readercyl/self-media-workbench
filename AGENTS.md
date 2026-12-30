# SelfMediaWorkbench · 协作规范

- 本仓为唯一代码真源，业务数据、密钥与 `.env` 严禁提交入仓；改完必跑 `py_compile`、`npm run check`、`python3 -m unittest discover -s tests -v`、`npm test`；按开发区根宪法分级——小修小改验证通过直推 `origin/main`，架构/契约/数据迁移与正式发版先停支线确认。
- 前端样式严格使用 `app/static/styles.css` 定义的 7 档字号（`--fs-*`）与 3 档字重（`--fw-*`），界面只留名称、数据、状态和按钮，不加解释性文案。
- 采集完整性判定、登录态失效归类、残缺不覆写当日好数据与失败日志统一维护在 `collectors/collector_contract.mjs`，严禁绕过契约层散落补丁。
- 统一数据库为 `<workspace>/数据/workbench.db`（SQLite WAL），`metrics_store.rebuild_db` 仅重建时序表，严禁删库或触碰内容表（`wb_items`、`wb_kv`）。
