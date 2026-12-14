# 模型配置自动获取与批量导入开发计划与需求台账

- **制定日期**：2026-12-01
- **涉及模块**：模型配置后端（`backend/app/services/llm.py`、`backend/app/schemas/models_cfg.py`、`backend/app/api/models_cfg.py`）与前端（`frontend/src/api/models.ts`、`frontend/src/views/ModelsView.vue`）

---

## 一、需求编号台账

| 需求编号 | 模块 | 名称 | 核心能力与验收边界 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| `REQ-MDL-001` | 后端 | 网关模型自动探测与批量创建接口 | 新增 `build_models_url` / `list_remote_models` 与 `POST /api/models/discover`、`POST /api/models/batch`；支持 OpenAI/Responses/常见版本后缀 URL 归一化、编辑/复用已有网关凭证、三种返回格式解析、保留斜杠模型 ID、去重与唯一默认模型保护、管理员权限门禁与密钥脱敏 | 已完成 |
| `REQ-MDL-002` | 前端 | 模型配置页单选下拉拉取与批量勾选导入 | 「新建/编辑模型」弹窗支持点击「获取模型」搜索建议选择（兼容纯手输）及联动填充显示名称；新增「批量获取模型」弹窗，支持手填或复用已有网关拉取列表、关键词过滤、去重标记 `已存在`、编辑名称与设定默认后一键批量创建 | 已完成 |

---

## 二、接口契约摘要（`REQ-MDL-001`）

### 2.1 `POST /api/models/discover`（仅管理员）
- **请求体**：`{ base_url?: string, api_key?: string, model_id?: number }`
  - 若提供 `model_id` 且请求未传入非空 `base_url` / `api_key`，自动回退读取对应 `ModelConfig` 记录的持久化配置（严禁向前端回传明文 `api_key`）。
- **响应体**：`{ models: [{ id: string, owned_by: string }], total: number }`
- **URL 归一化规则（`build_models_url`）**：
  - 剥离尾部 `/chat/completions` 或 `/responses`；
  - 若已以 `/models` 结尾则直接复用；
  - 若匹配版本前缀（如 `/v1`、`/v1beta`、`/compatible-mode/v1`、`/api/v3`、`/api/paas/v4`、`/v1beta/openai`）则拼接 `/models`；
  - 其余默认拼接 `/v1/models`。

### 2.2 `POST /api/models/batch`（仅管理员）
- **请求体**：`{ base_url?: string, api_key?: string, source_model_id?: number, protocol?: "chat_completions" | "responses", items: [{ name?: string, model_name: string, is_default?: boolean }], skip_existing?: boolean }`
- **约束与幂等**：
  - `items` 不能为空且单次最多 200 条；
  - 按 `(base_url.strip().rstrip("/").lower(), model_name.strip())` 识别已存在配置，当 `skip_existing=True` 时自动跳过并返回在 `skipped` 列表中；
  - 保持全局唯一默认模型约束（`uq_models_single_default`）：待导入项至多保留 1 条 `is_default=True`，并在写入前清除既有默认标记。
- **响应体**：`{ created: ModelOut[], skipped: string[] }`（所有 `ModelOut.api_key` 严格脱敏）。

---

## 三、自动化测试用例清单

| 用例编号 / 名称 | 验证目标 | 对应文件 |
| :--- | :--- | :--- |
| `test_build_models_url_normalization` | 验证无 `/v1`、`/v1`、`/chat/completions`、`/responses`、`/api/v3`、`/v1beta/openai`、`/models` 归一化输出 | `backend/tests/test_models_api.py` |
| `test_discover_models_formats_and_errors` | 验证 `{"data": ...}`、`{"models": ...}`、保留 `/` 模型 ID、去重与上游异常返回 400 | `backend/tests/test_models_api.py` |
| `test_discover_models_reuses_saved_key_when_editing` | 验证编辑态传 `model_id` 省略 `api_key` 时自动复用数据库密钥 | `backend/tests/test_models_api.py` |
| `test_batch_create_models_skip_existing_and_single_default` | 验证批量导入、跳过已存在项、复用 `source_model_id` 密钥及唯一默认模型约束 | `backend/tests/test_models_api.py` |
| `test_discover_and_batch_require_admin_when_auth_enabled` | 验证开启鉴权后普通用户返回 403、管理员返回 200 | `backend/tests/test_models_api.py` |
