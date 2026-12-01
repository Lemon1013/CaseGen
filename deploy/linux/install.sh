#!/usr/bin/env bash
set -euo pipefail

# CaseGen Linux 安装脚本：默认离线安装随包 wheels，也支持 --online 在线安装。

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
BACKEND_DIR="${REPO_ROOT}/backend"
WHEELS_DIR="${SCRIPT_DIR}/backend_wheels"
REQ_OFFLINE="${SCRIPT_DIR}/requirements-offline.txt"
REQ_ONLINE="${BACKEND_DIR}/requirements.txt"

MODE="offline"
PYTHON_BIN="${PYTHON_BIN:-python3}"

usage() {
  cat <<'EOF'
用法: ./deploy/linux/install.sh [选项]

选项:
  --online             使用 PyPI 在线安装 backend/requirements.txt（适配其他 Python 版本/架构）
  --offline            使用 deploy/linux/backend_wheels 离线安装（默认）
  --python <path>      指定 Python 3.11+ 解释器（默认: python3）
  -h, --help           显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --online)
      MODE="online"
      shift
      ;;
    --offline)
      MODE="offline"
      shift
      ;;
    --python)
      [[ $# -ge 2 ]] || { echo "[错误] --python 需要参数" >&2; exit 1; }
      PYTHON_BIN="$2"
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

if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "[错误] 未找到 ${PYTHON_BIN}，请先安装 Python 3.11+（离线包推荐 Python 3.12 x86_64）。" >&2
  exit 1
fi

if ! "${PYTHON_BIN}" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"; then
  echo "[错误] 需要 Python 3.11 或更高版本，当前为: $("${PYTHON_BIN}" --version 2>&1)" >&2
  exit 1
fi

if ! "${PYTHON_BIN}" -c "import venv, ensurepip" >/dev/null 2>&1; then
  echo "[错误] 当前 Python 缺少 venv/ensurepip 模块（Ubuntu/Debian 可安装 python3-venv）。" >&2
  exit 1
fi

cd "${BACKEND_DIR}"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[1/3] 创建虚拟环境 backend/.venv ..."
  "${PYTHON_BIN}" -m venv .venv
else
  echo "[1/3] 虚拟环境 backend/.venv 已存在，跳过创建。"
fi

VENV_PY="${BACKEND_DIR}/.venv/bin/python"

if [[ "${MODE}" == "offline" ]]; then
  if [[ ! -d "${WHEELS_DIR}" ]] || ! ls "${WHEELS_DIR}"/*.whl >/dev/null 2>&1; then
    echo "[错误] 未找到离线 wheel 目录 ${WHEELS_DIR}；如需联网安装请传 --online。" >&2
    exit 1
  fi
  echo "[2/3] 离线安装后端依赖（--no-index，不访问网络）..."
  if ! "${VENV_PY}" -m pip install --no-index --find-links "${WHEELS_DIR}" -r "${REQ_OFFLINE}"; then
    echo "[错误] 离线安装失败。离线 wheels 针对 Linux x86_64 + Python 3.12 构建；如目标机环境不同，请使用: $0 --online" >&2
    exit 1
  fi
else
  echo "[2/3] 在线安装后端依赖 (${REQ_ONLINE})..."
  "${VENV_PY}" -m pip install -r "${REQ_ONLINE}"
fi

echo "[3/3] 校验核心依赖导入..."
"${VENV_PY}" -c "import fastapi, uvicorn, sqlmodel, httpx, pypdf, docx, multipart, yaml; print('backend deps ok')"

echo
echo "后端安装完成！"
echo "  启动服务: ${SCRIPT_DIR}/start.sh"
if [[ -d "${REPO_ROOT}/dsh-plugins" ]]; then
  echo "  安装 DSH 插件: ${REPO_ROOT}/dsh-plugins/install-dsh-plugins.sh --profile <profile>"
  echo "  DSH 插件目录: ${REPO_ROOT}/dsh-plugins/"
fi
