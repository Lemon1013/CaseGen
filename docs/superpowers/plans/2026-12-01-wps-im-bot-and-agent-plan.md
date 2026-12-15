# 需求监控 WPS IM 机器人与需求分析 Agent 演进台账

- **制定日期**：2026-12-01
- **设计方案**：Phase 1 实现可插拔 `IMProvider` 抽象、WPS IM 自动拉群/两段式通知、项目人员配置及前端管理；Phase 2 演进独立需求分析 Agent（对接 DSH Web API）与群聊双向闭环。

---

## 一、Phase 1 需求编号台账（本期交付）

| 需求编号 | 模块 | 名称 | 核心能力与验收边界 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| `REQ-IM-001` | 后端底座 | IM 数据模型与 `0010` 迁移 | 新增 `im_channels`、`project_members`、`monitor_im_chats`、`monitor_im_messages` 表与 `monitor_configs` IM 字段，编写幂等迁移 `0010_im_channels_members_and_chats` | 已完成 |
| `REQ-IM-002` | 后端适配 | `IMProvider` 抽象与 `WpsImProvider` | 实现统一 `IMProvider` 协议与 `WpsImProvider`（Token 缓存续期、建群、拉人、发消息、连通性测试、自定义 Endpoint 覆盖、回调验签骨架）及 `/api/im-channels` 全局管理接口 | 已完成 |
| `REQ-IM-003` | 后端成员 | 项目人员配置管理接口 | 实现 `/api/projects/{id}/members` 项目级拉群成员 CRUD（姓名/角色/WPS User ID/工号/默认拉群开关/可选平台账号）与跨项目隔离 | 已完成 |
| `REQ-IM-004` | 流水线集成 | 两段式非阻塞建群通知与补发控制 | 接入 `pipeline.py`：收到版本幂等建群并发送开始分析通知，分析完成发送变更统计与版本详情链接；IM 故障不阻塞主流程，支持 `/im-chat` 查询与 `/im-notify` 一键补发，预留 `/api/im/callbacks/{provider}` 回调入库骨架 | 已完成 |
| `REQ-IM-005` | 前端界面 | 全局 IM 配置、项目人员抽屉与通知状态 | 新增 `ImChannelsDrawer.vue`、`ProjectMembersDrawer.vue`，更新 `SpaceManagementView.vue`、`MonitorConfigDrawer.vue`、`VersionDetailView.vue` | 已完成 |
| `REQ-IM-006` | 自动化测试 | Mock 单元测试与前端构建验收 | 新增 `backend/tests/test_im_notifications.py`（全 Mock 零外网覆盖迁移、鉴权、成员隔离、幂等建群、两段通知、失败降级与补发、回调幂等）及 `npm run build` 零报错 | 已完成 |

---

## 二、Phase 2 需求编号台账（后续规划）

| 需求编号 | 模块 | 名称 | 状态 |
| :--- | :--- | :--- | :--- |
| `REQ-AGENT-REQ-001` | 回调接入 | 启用 WPS 群聊事件回调实时监听 `@机器人` 与群消息归集 | 规划中 |
| `REQ-AGENT-REQ-002` | 需求分析 Agent | 对接 DSH Web API 打造独立需求分析 Agent，自动归属群聊补充并回写 `source_blocks.user_supplement` | 规划中 |
| `REQ-AGENT-REQ-003` | 存疑发群闭环 | Agent 自动识别 `gaps` / `AI待确认` 需求发群 `@相关角色` 确认并闭环触发重新汇总 | 规划中 |
