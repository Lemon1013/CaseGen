#!/usr/bin/env bash
set -euo pipefail

# CaseGen Linux 发布包打包脚本
# 产物：CaseGen-linux-YYYYMMDD-HHMMSS.tar.gz 及 .sha256

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"

OUTPUT_PATH=""
FORCE=false
SKIP_FRONTEND_BUILD=false
REFRESH_WHEELS=false
SKIP_SELFTEST=false

usage() {
  cat <<'EOF'
用法: ./deploy/linux/package.sh [选项]

选项:
  -o, --output <path>       输出 .tar.gz 路径（默认: <repo>/CaseGen-linux-YYYYMMDD-HHMMSS.tar.gz）
  -f, --force               覆盖已存在的输出文件
  --skip-frontend-build     跳过 npm run build（要求 frontend/dist 已存在）
  --refresh-wheels          重新下载 deploy/linux/backend_wheels
  --skip-selftest           跳过 DSH 守卫离线自测
  -h, --help                显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -o|--output)
      [[ $# -ge 2 ]] || { echo "[错误] -o/--output 需要路径参数" >&2; exit 1; }
      OUTPUT_PATH="$2"
      shift 2
      ;;
    -f|--force)
      FORCE=true
      shift
      ;;
    --skip-frontend-build)
      SKIP_FRONTEND_BUILD=true
      shift
      ;;
    --refresh-wheels)
      REFRESH_WHEELS=true
      shift
      ;;
    --skip-selftest)
      SKIP_SELFTEST=true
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

STAMP="$(date +%Y%m%d-%H%M%S)"
if [[ -z "${OUTPUT_PATH}" ]]; then
  OUTPUT_PATH="${REPO_ROOT}/CaseGen-linux-${STAMP}.tar.gz"
elif [[ "${OUTPUT_PATH}" != /* ]]; then
  OUTPUT_PATH="$(pwd)/${OUTPUT_PATH}"
fi

if [[ "${OUTPUT_PATH}" != *.tar.gz ]]; then
  echo "[错误] 输出路径必须以 .tar.gz 结尾: ${OUTPUT_PATH}" >&2
  exit 1
fi

CHECKSUM_PATH="${OUTPUT_PATH}.sha256"
if [[ "${FORCE}" != "true" ]] && [[ -e "${OUTPUT_PATH}" || -e "${CHECKSUM_PATH}" ]]; then
  echo "[错误] 输出文件已存在，请使用 -f/--force 覆盖: ${OUTPUT_PATH}" >&2
  exit 1
fi

for cmd in python3 npm node tar sha256sum; do
  command -v "${cmd}" >/dev/null 2>&1 || { echo "[错误] 缺少必需命令: ${cmd}" >&2; exit 1; }
done

# 1. 构建前端
if [[ "${SKIP_FRONTEND_BUILD}" != "true" ]]; then
  echo "[1/5] 构建前端生产包 (frontend/dist)..."
  (cd "${REPO_ROOT}/frontend" && npm run build)
else
  echo "[1/5] 跳过前端构建，复用已有 frontend/dist..."
fi

if [[ ! -f "${REPO_ROOT}/frontend/dist/index.html" ]]; then
  echo "[错误] 缺少 frontend/dist/index.html" >&2
  exit 1
fi

# 2. 准备 Linux 后端离线 wheels
WHEELS_DIR="${SCRIPT_DIR}/backend_wheels"
REQ_OFFLINE="${SCRIPT_DIR}/requirements-offline.txt"
PIP_BIN=""
if [[ -x "${REPO_ROOT}/backend/.venv/bin/pip" ]]; then
  PIP_BIN="${REPO_ROOT}/backend/.venv/bin/pip"
elif command -v pip3 >/dev/null 2>&1; then
  PIP_BIN="$(command -v pip3)"
fi

if [[ "${REFRESH_WHEELS}" == "true" ]] || [[ ! -d "${WHEELS_DIR}" ]] || ! ls "${WHEELS_DIR}"/*.whl >/dev/null 2>&1; then
  [[ -n "${PIP_BIN}" ]] || { echo "[错误] 未找到 pip，无法下载离线 wheels" >&2; exit 1; }
  echo "[2/5] 下载 Linux 离线 wheels 到 ${WHEELS_DIR}..."
  rm -rf "${WHEELS_DIR}"
  mkdir -p "${WHEELS_DIR}"
  "${PIP_BIN}" download -d "${WHEELS_DIR}" --only-binary=:all: -r "${REQ_OFFLINE}"
else
  echo "[2/5] 复用已有离线 wheels: ${WHEELS_DIR}"
fi

# 3. 组装暂存目录与独立 dsh-plugins/ 目录
TEMP_ROOT="$(mktemp -d /tmp/CaseGen-linux-pack-XXXXXX)"
cleanup() {
  rm -rf "${TEMP_ROOT}"
}
trap cleanup EXIT

STAGE_ROOT="${TEMP_ROOT}/CaseGen"
mkdir -p "${STAGE_ROOT}"

echo "[3/5] 复制项目源码与构建产物到暂存区..."
python3 - "${REPO_ROOT}" "${STAGE_ROOT}" <<'PY'
import os
import re
import shutil
import sys
from pathlib import Path

repo_root = Path(sys.argv[1]).resolve()
stage_root = Path(sys.argv[2]).resolve()

EXCLUDED_DIRS = {
    ".git",
    "data",
    "data-backups",
    ".venv",
    ".venv311",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    ".run",
    "secrets",
    ".claude",
    ".codex",
    ".cindy-worktrees",
    ".worktrees",
}

EXCLUDED_FILES = {".npmrc", ".pypirc", ".envrc", "credentials.json", "id_rsa"}
EXCLUDED_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12", ".pfx")

def is_excluded(rel_posix: str, is_dir: bool) -> bool:
    parts = rel_posix.split("/")
    if any(part in EXCLUDED_DIRS for part in parts):
        return True
    if rel_posix == "tools/scenario_benchmark/.qa" or rel_posix.startswith("tools/scenario_benchmark/.qa/"):
        return True
    if rel_posix == "deploy/win10/backend_wheels" or rel_posix.startswith("deploy/win10/backend_wheels/"):
        return True
    if rel_posix == "deploy/linux/dsh_plugins" or rel_posix.startswith("deploy/linux/dsh_plugins/"):
        return True
    name = parts[-1]
    if re.match(r"^\.env($|\.)", name) and name != ".env.example":
        return True
    if name in EXCLUDED_FILES:
        return True
    if not is_dir:
        if name.endswith(EXCLUDED_SUFFIXES):
            return True
        if re.match(r"^CaseGen-.*\.(zip|tar\.gz)(\.sha256)?$", name):
            return True
    return False

for dirpath, dirnames, filenames in os.walk(repo_root, topdown=True, followlinks=False):
    cur = Path(dirpath)
    rel_dir = "" if cur == repo_root else cur.relative_to(repo_root).as_posix()

    kept_dirs = []
    for d in dirnames:
        full_d = cur / d
        if full_d.is_symlink():
            continue
        rel_d = d if not rel_dir else f"{rel_dir}/{d}"
        if is_excluded(rel_d, True):
            continue
        (stage_root / rel_d).mkdir(parents=True, exist_ok=True)
        kept_dirs.append(d)
    dirnames[:] = kept_dirs

    for f in filenames:
        full_f = cur / f
        if full_f.is_symlink():
            continue
        rel_f = f if not rel_dir else f"{rel_dir}/{f}"
        if is_excluded(rel_f, False):
            continue
        dest = stage_root / rel_f
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(full_f, dest)
PY

echo "[4/5] 打包独立 dsh-plugins/ 目录（含自包含 bundle、skills 与 .tgz）..."
DSH_OUT="${STAGE_ROOT}/dsh-plugins"
mkdir -p "${DSH_OUT}/dist"

# 4a. casegen-review (自包含)
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-review" "${DSH_OUT}/casegen-review"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-review-tool-restrict" "${DSH_OUT}/casegen-review-tool-restrict"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-retrieval" "${DSH_OUT}/casegen-retrieval"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-retrieval-tool-restrict" "${DSH_OUT}/casegen-retrieval-tool-restrict"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-tool-restrict" "${DSH_OUT}/casegen-tool-restrict"

# 4b. casegen-testcase (打包为自包含 bundle：内嵌 tool-restrict、chat-scope 与 skills，去除本机绝对路径)
TESTCASE_DST="${DSH_OUT}/casegen-testcase"
mkdir -p "${TESTCASE_DST}/skills"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-testcase/cordis.patch.yml" "${TESTCASE_DST}/cordis.patch.yml"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-tool-restrict/casegen-tool-restrict-entry.mjs" "${TESTCASE_DST}/"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-tool-restrict/casegen-tool-restrict.mjs" "${TESTCASE_DST}/"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-tool-restrict/chat-scope.mjs" "${TESTCASE_DST}/"
cp -a "${REPO_ROOT}/deploy/dsh-presets/casegen-tool-restrict/tool-restrict.mjs" "${TESTCASE_DST}/"
cp -a "${REPO_ROOT}/.agents/skills/." "${TESTCASE_DST}/skills/"

python3 - "${TESTCASE_DST}" <<'PY'
import json
import sys
from pathlib import Path

dst = Path(sys.argv[1])
pkg = {
    "name": "@local/dsh-casegen-testcase-preset",
    "version": "1.1.0",
    "private": True,
    "type": "module",
    "exports": {
        "./package.json": "./package.json",
        "./casegen-tool-restrict-entry.mjs": "./casegen-tool-restrict-entry.mjs",
        "./casegen-tool-restrict.mjs": "./casegen-tool-restrict.mjs",
        "./chat-scope.mjs": "./chat-scope.mjs",
        "./tool-restrict.mjs": "./tool-restrict.mjs",
    },
    "files": [
        "cordis.patch.yml",
        "casegen-tool-restrict-entry.mjs",
        "casegen-tool-restrict.mjs",
        "chat-scope.mjs",
        "tool-restrict.mjs",
        "skills",
    ],
    "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
}
(dst / "package.json").write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

patch_file = dst / "cordis.patch.yml"
patch = patch_file.read_text(encoding="utf-8")
old_skill = "- /home/xinyu/文档/CODE/CaseGen/.agents/skills"
new_skill = "- !!js process.getBuiltinModule('node:path').join(process.getBuiltinModule('node:path').dirname(process.getBuiltinModule('node:module').createRequire(baseUrl).resolve('@local/dsh-casegen-testcase-preset/package.json')), 'skills')"
if old_skill not in patch:
    raise SystemExit(f"Expected customSkillDirs placeholder not found in {patch_file}")
patch = patch.replace(old_skill, new_skill)
old_guard = "@local/dsh-casegen-tool-restrict/casegen-tool-restrict-entry.mjs"
new_guard = "@local/dsh-casegen-testcase-preset/casegen-tool-restrict-entry.mjs"
if old_guard not in patch:
    raise SystemExit(f"Expected tool-restrict reference not found in {patch_file}")
patch = patch.replace(old_guard, new_guard)
patch_file.write_text(patch, encoding="utf-8")
PY

cp -a "${SCRIPT_DIR}/install-dsh-plugins.sh" "${DSH_OUT}/install-dsh-plugins.sh"
cp -a "${SCRIPT_DIR}/dsh-plugins-README.md" "${DSH_OUT}/README.md"

chmod +x \
  "${STAGE_ROOT}/deploy/linux/install.sh" \
  "${STAGE_ROOT}/deploy/linux/start.sh" \
  "${STAGE_ROOT}/deploy/linux/stop.sh" \
  "${STAGE_ROOT}/deploy/linux/package.sh" \
  "${STAGE_ROOT}/deploy/linux/install-dsh-plugins.sh" \
  "${DSH_OUT}/install-dsh-plugins.sh"

# 4c. 生成 .tgz 离线插件包
(cd "${DSH_OUT}/casegen-testcase" && npm pack --silent --pack-destination "${DSH_OUT}/dist")
(cd "${DSH_OUT}/casegen-review" && npm pack --silent --pack-destination "${DSH_OUT}/dist")
(cd "${DSH_OUT}/casegen-retrieval" && npm pack --silent --pack-destination "${DSH_OUT}/dist")
(cd "${DSH_OUT}/casegen-tool-restrict" && npm pack --silent --pack-destination "${DSH_OUT}/dist")

if [[ "${SKIP_SELFTEST}" != "true" ]]; then
  node "${DSH_OUT}/casegen-tool-restrict/selftest.mjs"
  node "${DSH_OUT}/casegen-review-tool-restrict/selftest.mjs"
  node "${DSH_OUT}/casegen-retrieval-tool-restrict/selftest.mjs"
  node "${DSH_OUT}/casegen-retrieval-tool-restrict/scope-selftest.mjs"
fi

# 5. 打包前一致性与敏感文件检查
echo "[5/5] 校验打包内容并生成 tar.gz..."
python3 - "${STAGE_ROOT}" <<'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1])
required = [
    "backend/app/main.py",
    "frontend/dist/index.html",
    ".agents/skills/api-testing-expert/SKILL.md",
    ".agents/skills/webapp-testing-expert/SKILL.md",
    "deploy/linux/install.sh",
    "deploy/linux/start.sh",
    "deploy/linux/stop.sh",
    "deploy/linux/requirements-offline.txt",
    "dsh-plugins/install-dsh-plugins.sh",
    "dsh-plugins/README.md",
    "dsh-plugins/casegen-testcase/package.json",
    "dsh-plugins/casegen-testcase/cordis.patch.yml",
    "dsh-plugins/casegen-testcase/chat-scope.mjs",
    "dsh-plugins/casegen-testcase/skills/api-testing-expert/SKILL.md",
    "dsh-plugins/casegen-review/package.json",
    "dsh-plugins/casegen-review/cordis.patch.yml",
    "dsh-plugins/casegen-review/review-tool-restrict.mjs",
    "dsh-plugins/casegen-retrieval/package.json",
    "dsh-plugins/casegen-retrieval/cordis.patch.yml",
    "dsh-plugins/casegen-retrieval/retrieval-tool-restrict.mjs",
    "dsh-plugins/casegen-retrieval/retrieval-scope.mjs",
    "dsh-plugins/casegen-retrieval-tool-restrict/scope-selftest.mjs",
    "dsh-plugins/dist/local-dsh-casegen-testcase-preset-1.1.0.tgz",
    "dsh-plugins/dist/local-dsh-casegen-review-preset-1.0.0.tgz",
    "dsh-plugins/dist/local-dsh-casegen-retrieval-preset-1.1.0.tgz",
    "dsh-plugins/dist/local-dsh-casegen-tool-restrict-1.1.0.tgz",
]
for rel in required:
    if not (root / rel).is_file():
        raise SystemExit(f"Package validation failed: missing {rel}")

wheels = list((root / "deploy/linux/backend_wheels").glob("*.whl"))
if not wheels:
    raise SystemExit("Package validation failed: deploy/linux/backend_wheels has no .whl files")

testcase_patch = (root / "dsh-plugins/casegen-testcase/cordis.patch.yml").read_text(encoding="utf-8")
if "/home/xinyu" in testcase_patch:
    raise SystemExit("Package validation failed: hardcoded /home/xinyu remains in dsh-plugins/casegen-testcase/cordis.patch.yml")

for p in root.rglob("*"):
    rel = p.relative_to(root).as_posix()
    name = p.name
    if name in {".env", ".git", ".venv", ".venv311", "node_modules"}:
        raise SystemExit(f"Package validation failed: forbidden entry {rel}")
    if p.is_file() and name.endswith((".db", ".sqlite", ".sqlite3", ".pem", ".key")):
        raise SystemExit(f"Package validation failed: forbidden file {rel}")
print(f"Validation passed ({len(wheels)} Linux wheels, self-contained dsh-plugins/).")
PY

mkdir -p "$(dirname -- "${OUTPUT_PATH}")"
TEMP_TAR="${TEMP_ROOT}/package.tar.gz"
tar -C "${TEMP_ROOT}" -czf "${TEMP_TAR}" CaseGen

if [[ "${FORCE}" == "true" ]]; then
  rm -f "${OUTPUT_PATH}" "${CHECKSUM_PATH}"
fi
mv "${TEMP_TAR}" "${OUTPUT_PATH}"
(cd "$(dirname -- "${OUTPUT_PATH}")" && sha256sum "$(basename -- "${OUTPUT_PATH}")" > "${CHECKSUM_PATH}")

echo
echo "打包完成："
echo "  Archive: ${OUTPUT_PATH} ($(du -h "${OUTPUT_PATH}" | cut -f1))"
echo "  SHA256 : $(cat "${CHECKSUM_PATH}")"
