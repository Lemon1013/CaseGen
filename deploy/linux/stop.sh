#!/usr/bin/env bash
set -euo pipefail

# CaseGen Linux 停止脚本

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
PID_FILE="${REPO_ROOT}/.run/casegen.pid"

if [[ ! -f "${PID_FILE}" ]]; then
  echo "CaseGen 未记录运行中的进程 (${PID_FILE} 不存在)。"
  exit 0
fi

pid="$(cat -- "${PID_FILE}" 2>/dev/null || true)"
if [[ -z "${pid}" ]] || ! [[ "${pid}" =~ ^[0-9]+$ ]]; then
  echo "[警告] PID 文件内容无效，已清理 ${PID_FILE}"
  rm -f "${PID_FILE}"
  exit 0
fi

if ! kill -0 "${pid}" 2>/dev/null; then
  rm -f "${PID_FILE}"
  echo "进程 PID=${pid} 已退出，已清理 PID 文件。"
  exit 0
fi

cmd="$(ps -p "${pid}" -o args= 2>/dev/null || true)"
if [[ "${cmd}" != *"uvicorn"* || "${cmd}" != *"app.main:app"* ]]; then
  echo "[警告] PID=${pid} 不是 CaseGen uvicorn 进程 (${cmd})，跳过终止并清理 PID 文件。" >&2
  rm -f "${PID_FILE}"
  exit 1
fi

kill -TERM "${pid}"
for _ in $(seq 1 20); do
  if ! kill -0 "${pid}" 2>/dev/null; then
    rm -f "${PID_FILE}"
    echo "CaseGen 已停止 (PID=${pid})。"
    exit 0
  fi
  sleep 0.25
done

echo "进程未在 5s 内退出，发送 SIGKILL (PID=${pid})..."
kill -KILL "${pid}" 2>/dev/null || true
rm -f "${PID_FILE}"
echo "CaseGen 已强制停止 (PID=${pid})。"
