#!/usr/bin/env bash
set -euo pipefail

# CaseGen Linux 单进程启动脚本（后端 API + 前端 dist 静态托管）

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
BACKEND_DIR="${REPO_ROOT}/backend"
VENV_PY="${BACKEND_DIR}/.venv/bin/python"
RUN_DIR="${REPO_ROOT}/.run"
PID_FILE="${RUN_DIR}/casegen.pid"
LOG_FILE="${RUN_DIR}/casegen.log"

FOREGROUND=false
PORT_OVERRIDE=""
HOST_OVERRIDE=""

usage() {
  cat <<'EOF'
用法: ./deploy/linux/start.sh [选项]

选项:
  -f, --foreground     前台运行（默认后台启动并写入 .run/casegen.pid）
  -d, --daemon         后台运行（默认）
  --host <addr>        监听地址（默认: 0.0.0.0）
  --port <port>        监听端口（默认: 8000）
  -h, --help           显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -f|--foreground)
      FOREGROUND=true
      shift
      ;;
    -d|--daemon)
      FOREGROUND=false
      shift
      ;;
    --host)
      [[ $# -ge 2 ]] || { echo "[错误] --host 需要参数" >&2; exit 1; }
      HOST_OVERRIDE="$2"
      shift 2
      ;;
    --port)
      [[ $# -ge 2 ]] || { echo "[错误] --port 需要参数" >&2; exit 1; }
      PORT_OVERRIDE="$2"
      shift 2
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

if [[ ! -x "${VENV_PY}" ]]; then
  echo "[错误] 未找到 ${VENV_PY}，请先执行 ${SCRIPT_DIR}/install.sh" >&2
  exit 1
fi

if [[ ! -f "${REPO_ROOT}/frontend/dist/index.html" ]]; then
  echo "[警告] 未找到 frontend/dist/index.html，仅提供 API 接口（无前端页面）。" >&2
fi

if [[ -f "${PID_FILE}" ]]; then
  old_pid="$(cat -- "${PID_FILE}" 2>/dev/null || true)"
  if [[ -n "${old_pid}" ]] && kill -0 "${old_pid}" 2>/dev/null; then
    old_cmd="$(ps -p "${old_pid}" -o args= 2>/dev/null || true)"
    if [[ "${old_cmd}" == *"uvicorn"* && "${old_cmd}" == *"app.main:app"* ]]; then
      echo "CaseGen 已在运行中 (PID=${old_pid})。如需重启请先执行 ${SCRIPT_DIR}/stop.sh"
      exit 0
    fi
  fi
  rm -f "${PID_FILE}"
fi

# 加载 backend/.env（如果存在），但不覆盖外部已显式导出的环境变量
if [[ -f "${BACKEND_DIR}/.env" ]]; then
  while IFS= read -r raw_line || [[ -n "${raw_line}" ]]; do
    line="${raw_line%$'\r'}"
    [[ -z "${line}" || "${line}" =~ ^[[:space:]]*# ]] && continue
    [[ "${line}" == *=* ]] || continue
    key="${line%%=*}"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    val="${line#*=}"
    [[ "${key}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    if [[ -z "${!key+x}" ]]; then
      if [[ ( "${val}" == \"*\" && "${val}" == *\" ) || ( "${val}" == \'*\' && "${val}" == *\' ) ]]; then
        val="${val:1:${#val}-2}"
      fi
      export "${key}=${val}"
    fi
  done < "${BACKEND_DIR}/.env"
fi

export HOST="${HOST_OVERRIDE:-${HOST:-0.0.0.0}}"
export PORT="${PORT_OVERRIDE:-${PORT:-8000}}"
export DSH_BASE_URL="${DSH_BASE_URL:-http://127.0.0.1:31800/api/v1}"
export AGENT_ENABLED="${AGENT_ENABLED:-true}"
export AGENT_MAX_CONCURRENT="${AGENT_MAX_CONCURRENT:-4}"
export AGENT_WORKSPACE_ROOT="${AGENT_WORKSPACE_ROOT:-~/.casegen/agent-workspace}"
export AGENT_FIRST_TOKEN_TIMEOUT_SEC="${AGENT_FIRST_TOKEN_TIMEOUT_SEC:-600}"
export AGENT_STALL_TIMEOUT_SEC="${AGENT_STALL_TIMEOUT_SEC:-300}"
export AGENT_SKILLS_DIR="${AGENT_SKILLS_DIR:-.agents/skills}"
export AGENT_PRESET="${AGENT_PRESET:-}"
export REVIEW_EXECUTOR="${REVIEW_EXECUTOR:-llm}"
export REVIEW_AGENT_PRESET="${REVIEW_AGENT_PRESET:-casegen-review}"
export REVIEW_AGENT_MODEL="${REVIEW_AGENT_MODEL:-}"
export REVIEW_AGENT_TIMEOUT_SEC="${REVIEW_AGENT_TIMEOUT_SEC:-1200}"
export RETRIEVAL_EXECUTOR="${RETRIEVAL_EXECUTOR:-standard}"
export RETRIEVAL_AGENT_PRESET="${RETRIEVAL_AGENT_PRESET:-casegen-retrieval}"
export RETRIEVAL_AGENT_MAX_TOOL_CALLS="${RETRIEVAL_AGENT_MAX_TOOL_CALLS:-24}"

cd "${BACKEND_DIR}"

if [[ "${FOREGROUND}" == "true" ]]; then
  echo "启动 CaseGen（前台）：http://127.0.0.1:${PORT}"
  exec "${VENV_PY}" -m uvicorn app.main:app --host "${HOST}" --port "${PORT}"
fi

mkdir -p "${RUN_DIR}"
nohup "${VENV_PY}" -m uvicorn app.main:app --host "${HOST}" --port "${PORT}" > "${LOG_FILE}" 2>&1 &
pid=$!
echo "${pid}" > "${PID_FILE}"

# 等待端口就绪或提前退出检测
ready=false
for _ in $(seq 1 30); do
  if ! kill -0 "${pid}" 2>/dev/null; then
    rm -f "${PID_FILE}"
    echo "[错误] CaseGen 启动失败，日志末尾如下：" >&2
    tail -n 30 "${LOG_FILE}" >&2 || true
    exit 1
  fi
  if "${VENV_PY}" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/api/health', timeout=1).read()" >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 0.5
done

echo "CaseGen 已启动 (PID=${pid})"
echo "  访问地址: http://127.0.0.1:${PORT}"
echo "  健康检查: http://127.0.0.1:${PORT}/api/health ($([[ "${ready}" == "true" ]] && echo 'ok' || echo 'starting'))"
echo "  日志文件: ${LOG_FILE}"
echo "  停止服务: ${SCRIPT_DIR}/stop.sh"
