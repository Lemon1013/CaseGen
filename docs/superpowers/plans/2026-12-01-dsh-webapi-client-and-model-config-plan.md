# DSH Web API 工具类与 DshHub 实例模型配置需求台账

- **制定日期**：2026-12-01
- **接口依据**：`https://github.com/toddpan/dsh-webapi/blob/main/README.md`
- **建设目标**：构建通用 `DshWebApiClient` 工具类封装 `dsh-web-service` 常用管理/配置面 REST 接口，并在「Agent 配置」双 Tab 中提供 DshHub 实例创建后的默认模型查看/切换能力以及 Tab 1 实时拉取实例 `models`/`presets` 快捷选择能力。

---

## 需求编号台账

| 需求编号 | 模块 | 名称 | 核心能力与验收边界 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| `REQ-DSH-WEBAPI-001` | 后端工具类 | `DshWebApiClient` 通用客户端 | 新建 `backend/app/services/dsh_webapi_client.py`，封装 `system/status`、`models`、`models/default`（GET/PUT）、`providers`、`presets`、`settings`（GET/PATCH）、`skills`；复用 `prepare_loopback_request` 与 `502/503` 休眠唤醒退避重试 | 已完成 |
| `REQ-DSH-WEBAPI-002` | 后端接口 | 实例模型配置与运行时拉取接口 | 新增 `GET /api/dshhub/spaces/{id}/models`、`PUT /api/dshhub/spaces/{id}/models/default`（支持同步更新已绑定 `AgentConfig.default_model`）及 `POST /api/agent-configs/inspect-runtime` | 已完成 |
| `REQ-DSH-WEBAPI-003` | 前端界面 | 「配置模型」弹窗与「从实例拉取」下拉 | Tab 2「DshHub 动态实例」每行新增「配置模型」弹窗；Tab 1「Agent 模块配置」编辑抽屉新增「从实例拉取」一键加载 `models`/`presets` 下拉项 | 已完成 |
| `REQ-DSH-WEBAPI-004` | 自动化测试 | Mock 单元测试与前端构建验收 | 新增 `backend/tests/test_dsh_webapi_client.py` 覆盖客户端全部方法、502 唤醒重试、DshHub 模型切换同步、runtime inspect，并通过 `pytest` 与 `npm run build` | 已完成 |
