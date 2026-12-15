#!/usr/bin/env bash
set -euo pipefail

# CaseGen DSH 插件安装脚本（位于独立目录 dsh-plugins/ 下）

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d "${SCRIPT_DIR}/casegen-testcase" ]]; then
  PLUGINS_ROOT="${SCRIPT_DIR}"
elif [[ -d "${SCRIPT_DIR}/../../dsh-plugins/casegen-testcase" ]]; then
  PLUGINS_ROOT="$(cd -- "${SCRIPT_DIR}/../../dsh-plugins" && pwd)"
else
  echo "[错误] 未找到 dsh-plugins/casegen-testcase 目录。" >&2
  exit 1
fi

PROFILE=""
INIT_TEMPLATE="web"
USE_TGZ=true
RUN_SELFTEST=true

usage() {
  cat <<'EOF'
用法: ./dsh-plugins/install-dsh-plugins.sh [选项]

将 CaseGen 的三个自包含 DSH 插件包安装到指定的 DSH profile：
  1) @local/dsh-casegen-testcase-preset (casegen-testcase，内含工具守卫、项目知识库 MCP 范围守卫与专家技能)
  2) @local/dsh-casegen-review-preset   (casegen-review，内含只读路径守卫)
  3) @local/dsh-casegen-retrieval-preset (casegen-retrieval，内含知识源范围守卫)

选项:
  --profile <name>          目标 DSH profile 名称（例如 web / headless / casegen）
  --from-default <tpl>      若 profile 尚不存在，使用的初始化模板（默认: web）
  --dir                     使用解压目录链接安装（默认使用 dist/*.tgz 离线归档安装）
  --skip-selftest           跳过离线守卫自测
  -h, --help                显示帮助

提示:
  - 若目标环境使用 DSH Electron 的 "desktop" profile，DSH CLI 会拒绝直接管理 desktop；
    请在 Electron 插件管理界面或 plugin_manager 工具中通过 action=install_bundle 安装：
      * dsh-plugins/dist/local-dsh-casegen-testcase-preset-1.1.0.tgz
      * dsh-plugins/dist/local-dsh-casegen-review-preset-1.0.0.tgz
      * dsh-plugins/dist/local-dsh-casegen-retrieval-preset-1.1.0.tgz
    （或直接填入三个 preset 目录的绝对路径）
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)
      [[ $# -ge 2 ]] || { echo "[错误] --profile 需要参数" >&2; exit 1; }
      PROFILE="$2"
      shift 2
      ;;
    --from-default)
      [[ $# -ge 2 ]] || { echo "[错误] --from-default 需要参数" >&2; exit 1; }
      INIT_TEMPLATE="$2"
      shift 2
      ;;
    --dir)
      USE_TGZ=false
      shift
      ;;
    --skip-selftest)
      RUN_SELFTEST=false
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[错误] 未知参数: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

TESTCASE_DIR="${PLUGINS_ROOT}/casegen-testcase"
REVIEW_DIR="${PLUGINS_ROOT}/casegen-review"
RETRIEVAL_DIR="${PLUGINS_ROOT}/casegen-retrieval"
TESTCASE_TGZ="${PLUGINS_ROOT}/dist/local-dsh-casegen-testcase-preset-1.1.0.tgz"
REVIEW_TGZ="${PLUGINS_ROOT}/dist/local-dsh-casegen-review-preset-1.0.0.tgz"
RETRIEVAL_TGZ="${PLUGINS_ROOT}/dist/local-dsh-casegen-retrieval-preset-1.1.0.tgz"

if [[ "${RUN_SELFTEST}" == "true" ]]; then
  if command -v node >/dev/null 2>&1; then
    echo "[1/3] 运行 DSH 插件守卫离线自测..."
    node "${PLUGINS_ROOT}/casegen-tool-restrict/selftest.mjs"
    node "${PLUGINS_ROOT}/casegen-review-tool-restrict/selftest.mjs"
    node "${PLUGINS_ROOT}/casegen-retrieval-tool-restrict/selftest.mjs"
    node "${PLUGINS_ROOT}/casegen-retrieval-tool-restrict/scope-selftest.mjs"
  else
    echo "[警告] 未找到 node，跳过守卫自测。"
  fi
fi

if [[ -z "${PROFILE}" ]]; then
  echo "[提示] 未指定 --profile，已输出可用插件包路径："
  echo "  - casegen-testcase (dir): ${TESTCASE_DIR}"
  echo "  - casegen-testcase (tgz): ${TESTCASE_TGZ}"
  echo "  - casegen-review   (dir): ${REVIEW_DIR}"
  echo "  - casegen-review   (tgz): ${REVIEW_TGZ}"
  echo "  - casegen-retrieval (dir): ${RETRIEVAL_DIR}"
  echo "  - casegen-retrieval (tgz): ${RETRIEVAL_TGZ}"
  echo
  echo "CLI 安装示例: $0 --profile web"
  exit 0
fi

if [[ "${PROFILE,,}" == "desktop" ]]; then
  echo "[提示] DSH 的 desktop profile 由 Electron 独占管理，CLI 不允许直接修改。"
  echo "请在 DSH Electron 插件管理入口中安装以下三个本地包（任选目录或 .tgz）："
  echo "  1. ${TESTCASE_TGZ}"
  echo "     (或目录: ${TESTCASE_DIR})"
  echo "  2. ${REVIEW_TGZ}"
  echo "     (或目录: ${REVIEW_DIR})"
  echo "  3. ${RETRIEVAL_TGZ}"
  echo "     (或目录: ${RETRIEVAL_DIR})"
  exit 0
fi

if ! command -v dsh >/dev/null 2>&1; then
  echo "[错误] 未在 PATH 中找到 dsh 命令，请先安装 @deepseek-ai/dsh。" >&2
  exit 1
fi

DSH_HOME_DIR="${DSH_HOME:-${HOME}/.dsh}"
PROFILE_DIR="${DSH_HOME_DIR}/profiles/${PROFILE}"

if [[ ! -f "${PROFILE_DIR}/package.json" ]]; then
  echo "[2/3] 初始化 DSH profile '${PROFILE}' (模板: ${INIT_TEMPLATE})..."
  dsh --profile "${PROFILE}" --from-default-profile "${INIT_TEMPLATE}" --dump-config >/dev/null
else
  echo "[2/3] 使用已有 DSH profile '${PROFILE}' (${PROFILE_DIR})..."
fi

if [[ "${USE_TGZ}" == "true" ]]; then
  SPEC_TESTCASE="${TESTCASE_TGZ}"
  SPEC_REVIEW="${REVIEW_TGZ}"
  SPEC_RETRIEVAL="${RETRIEVAL_TGZ}"
else
  SPEC_TESTCASE="${TESTCASE_DIR}"
  SPEC_REVIEW="${REVIEW_DIR}"
  SPEC_RETRIEVAL="${RETRIEVAL_DIR}"
fi

echo "[3/3] 安装插件包到 profile '${PROFILE}'..."
dsh plugin --profile "${PROFILE}" add "${SPEC_TESTCASE}" "${SPEC_REVIEW}" "${SPEC_RETRIEVAL}"

echo "校验配置合成 (--dump-config)..."
dump_config="$(dsh --profile "${PROFILE}" --dump-config)"
for preset in casegen-testcase casegen-review casegen-retrieval; do
  if ! printf '%s\n' "${dump_config}" | grep -E "id: ${preset}([[:space:]]|$)" >/dev/null; then
    echo "[错误] 合成配置缺少 preset: ${preset}" >&2
    exit 1
  fi
  echo "  已确认 preset: ${preset}"
done

echo
echo "DSH 插件安装完成！"
echo "后续请确认："
echo "  1. 目标 DSH profile 已安装并启用 dsh-web-service（监听 127.0.0.1:31800）"
echo "  2. 启动 DSH 后检查: curl -s http://127.0.0.1:31800/api/v1/presets"
echo "  3. 如需启用专用预设，在 CaseGen 的 backend/.env 中设置："
echo "     AGENT_PRESET=casegen-testcase"
echo "     REVIEW_EXECUTOR=dsh"
echo "     REVIEW_AGENT_PRESET=casegen-review"
echo "     RETRIEVAL_EXECUTOR=dsh"
echo "     RETRIEVAL_AGENT_PRESET=casegen-retrieval"
echo "     RETRIEVAL_AGENT_MAX_TOOL_CALLS=24"
echo "  4. 在同一个 DSH profile 配置知识库 MCP，并使 CaseGen 与 DSH 共享工作区的绝对路径。"
