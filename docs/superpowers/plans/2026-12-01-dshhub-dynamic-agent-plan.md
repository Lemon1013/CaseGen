# DshHub 动态 Agent 实例管理需求台账

- **制定日期**：2026-12-01
- **接口依据**：`d:\同步WORK\CaseGen\docs\dshhub-接入说明SERVICE-API.md`
- **建设目标**：在「Agent 配置」页新增「DshHub 动态实例」子页签，接入 DshHub 服务空间机器接口（`Bearer dshm_`），实现动态创建 Docker Agent 实例、异步轮询就绪、失败重试、数据令牌（`dshk_`）管理与一键绑定到系统/项目/模块级 `AgentConfig`。

---

## 需求编号台账

| 需求编号 | 模块 | 名称 | 核心能力与验收边界 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| `REQ-DSHHUB-001` | 后端底座 | DshHub 数据模型与 `0012` 迁移 | 新增 `dshhub_settings`（全局唯一接入配置）与 `dshhub_spaces`（托管台账与 `dshk_` 持久化），为 `agent_configs` 扩展 `dshhub_space_id` 外键列，编写幂等迁移 `0012_dshhub_spaces` | 已完成 |
| `REQ-DSHHUB-002` | 客户端与唤醒重试 | `dshhub_client` 封装与 `agent_gateway` 502/503 退避重试 | 封装 `/api/service/v1/spaces*` 与 `/keys*` 机器接口、CaseGen `ModelConfig` 到 DshHub `model` 自动映射；`agent_gateway._request` 对 502/503 休眠唤醒增加指数退避重试（不重试 `prompt-stream`） | 已完成 |
| `REQ-DSHHUB-003` | 后端接口 | `/api/dshhub/*` 管理与绑定接口 | 实现全局配置读写与测试、空间列表同步、三模式动态建空间（镜像默认/导入模型配置/手动填写）、轮询刷新、失败重试、同步删除（连带解绑 `AgentConfig`）、一键绑定到指定作用域/模块、数据令牌追加/吊销 | 已完成 |
| `REQ-DSHHUB-004` | 前端界面 | Agent 配置页双 Tab 与 `DshHubSpacesPanel` | 在 `AgentConfigView.vue` 新增顶栏 Tab「1. Agent 模块配置 / 2. DshHub 动态实例」，含全局连接条、自动轮询、动态创建抽屉、一键绑定弹窗、数据令牌管理抽屉及绑定来源标识 | 已完成 |
| `REQ-DSHHUB-005` | 自动化测试 | Mock 单元测试与前端构建验收 | 新增 `backend/tests/test_dshhub.py`（全 Mock 零外网覆盖迁移、设置、三模式创建、轮询/重试/删除解绑、一键绑定、令牌管理、502 唤醒重试）及 `npm run build` 零报错 | 已完成 |
