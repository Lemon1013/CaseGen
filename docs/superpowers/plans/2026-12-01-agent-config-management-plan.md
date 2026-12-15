# 多模块、多项目 Agent 配置管理需求台账

- **制定日期**：2026-12-01
- **建设目标**：将原先分散在 `.env` 中的 Agent（DSH）配置收拢到管理界面，支持**系统全局**与**项目专属**两级作用域，支持按模块区分配置（如 `global` 默认全局、`requirement_analysis` 需求分析、`case_generation` 方案用例生成），并支持为每个 Agent 独立绑定 **Skills**、**Prompt 模板**与**专属系统提示词**。

---

## 需求编号台账

| 需求编号 | 模块 | 名称 | 核心能力与验收边界 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| `REQ-AGT-CFG-001` | 后端底座 | `AgentConfig` 数据模型与 `0011` 迁移 | 新增 `agent_configs` 表（含 `project_id`、`module_key`、`runtime_type`、`base_url`、`api_token`、`agent_preset`、`default_model`、`skills_json`、`prompt_template_id`、`system_prompt` 及超时/并发参数），编写幂等迁移 `0011_agent_configs` | 已完成 |
| `REQ-AGT-CFG-002` | 运行时解析 | 4 级继承解析与运行时接入 | 实现 `resolve_agent_config`（项目模块 > 项目默认全局 > 系统模块 > 系统默认全局 > 环境变量兜底）；扩展 `agent_gateway.py` 支持单次覆盖 `base_url`/`api_token`/`first_token_timeout_sec` 及 `test_connection`；接入 `agent_turn.py` 生效配置与 Skill/Prompt 注入 | 已完成 |
| `REQ-AGT-CFG-003` | 后端接口 | Agent 配置管理 REST API | 实现 `/api/agent-configs`（列表、元信息、生效预览、CRUD、Token 脱敏、连通性测试），保证 `(project_id, module_key)` 唯一性，配置读写与测试均校验管理员权限，禁止绑定或注入私有模板，共享模板转私有后停止使用 | 已完成 |
| `REQ-AGT-CFG-004` | 前端管理界面 | 系统管理「Agent 配置」页与项目快捷入口 | 新增 `/agent-configs` 管理页（系统全局/项目作用域切换、模块卡片、`global`/`requirement_analysis`/`case_generation` 及自定义模块配置、Skill 多选、Prompt 模板与系统提示词编辑、生效继承预览、连通性测试），在项目管理页每行增加「Agent 配置」快捷入口 | 已完成 |
| `REQ-AGT-CFG-005` | 自动化测试 | Mock 单元测试与前端构建验收 | 新增 `backend/tests/test_agent_configs.py`（覆盖 `0011` 迁移幂等、CRUD 与唯一性冲突、Token 脱敏、4 级继承优先级、Mock 连通性测试、运行时 Prompt/Skill 注入），运行 `pytest` 与 `npm run build` 零报错 | 已完成 |
