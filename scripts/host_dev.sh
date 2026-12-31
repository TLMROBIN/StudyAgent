#!/usr/bin/env bash
# 宿主机轻量启动：无 Docker，仅 2 个进程（uvicorn + vite dev），抗沙箱重置。
#
# 为什么：本沙箱每 ~30 分钟重置一次并清空 /var/lib/docker，容器化路径每次都要重拉镜像+重建
# （8~10 分钟重负载）。本脚本全部落在 /workspace 磁盘（重置不丢）：
#   - 依赖装进 .venv（首次 3~5 分钟，之后零安装）
#   - SQLite 直用（.env 已配）
#   - ChromaDB 内嵌 persistent 模式（进程内，无需 chromadb 容器）
#   - Redis 用不可达地址 → store_service 回退 MemoryStore（无需 redis 容器）
#   - vite dev 自带 /api → 8001 代理（无需 nginx 容器）
#
# 用法（三个终端或 nohup）：
#   bash scripts/host_dev.sh setup      # 首次：装 .venv（幂等，已装自动跳过）
#   bash scripts/host_dev.sh backend    # 后端 API  http://127.0.0.1:8001/health
#   bash scripts/host_dev.sh frontend   # 前端      http://127.0.0.1:8098/（默认端口，PORT=xxx 可换）
#   bash scripts/host_dev.sh accounts   # 测试账户令牌（admin/student）
#
# 注意：LLM API Key 在 .env 留空位；答疑不产出时填 MiniMax/Qwen Key。
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)

export PIP_CACHE_DIR="$ROOT/.pip-cache"   # pip 缓存放 /workspace，重置后重装可复用

# 后端进程级环境覆盖（只影响本进程，不改 .env、不影响 docker compose 用法）
export CHROMADB_MODE=persistent            # 内嵌模式：CHROMADB_HOST/PORT 被忽略
export REDIS_URL=redis://127.0.0.1:6379/0  # 本机无 redis-server → MemoryStore 回退
export LOCAL_PASSWORD_LOGIN_ENABLED=1      # 登录页显示「临时登录」表单（/api/auth/local/login 仅本机开启）
# .env 里的 DATABASE_URL 是容器路径（/app/data），宿主机跑需指向仓库 data/（env 变量优先于 .env）
export DATABASE_URL="sqlite:///$ROOT/data/studyagent.db"
# ensure_test_accounts.py 直跑时同样依赖上面的环境覆盖；其 import 即建立 engine，必须在 exec 前导出
# （accounts 子命令经本脚本执行，天然继承；容器/Docker 用法不受影响，见 .env 注释）

PY="$ROOT/.venv/bin/python"

setup_venv() {
  if [[ ! -x "$PY" ]]; then
    echo "[host] 创建 venv..."
    python3 -m venv .venv
    "$PY" -m pip install -q --upgrade pip -i https://mirrors.aliyun.com/pypi/simple
  fi
  if ! "$PY" -c "import fastapi, chromadb, fitz" > /dev/null 2>&1; then
    echo "[host] 安装后端依赖（首次约 3~5 分钟）..."
    "$PY" -m pip install -q -r backend/requirements.local.txt -i https://mirrors.aliyun.com/pypi/simple
  fi
  echo "[host] venv 就绪"
}

case "${1:-}" in
  setup)
    setup_venv
    ;;
  backend)
    setup_venv
    mkdir -p data
    echo "[host] 后端: http://127.0.0.1:8001  健康检查: curl -fsS http://127.0.0.1:8001/health"
    exec "$PY" -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
    ;;
  frontend)
    # 用专用变量 FRONT_PORT，不要用 PORT：平台环境已导出 PORT=3000（冻结网关端口），会误占
    echo "[host] 前端: http://127.0.0.1:${FRONT_PORT:-8098}/  （/api 已代理到 8001）"
    cd frontend
    exec npm run dev -- --host 0.0.0.0 --port "${FRONT_PORT:-8098}"
    ;;
  frontend-gw)
    # 网关子路径适配模式：按 /<FRONT_PORT>/ 为 base 构建，静态托管 + /api 代理。
    # 供 https://<域名>/<端口>/ 访问（网关 stripPrefix 剥前缀，服务器按裸路径响应）。
    local_port="${FRONT_PORT:-8098}"
    if [[ ! -f frontend/dist/index.html || -n "${REBUILD_FRONT:-}" ]]; then
      echo "[host] 按 base=/${local_port}/ 构建前端（REBUILD_FRONT=1 可强制重建）..."
      (cd frontend && VITE_PUBLIC_BASE="/${local_port}/" VITE_TOKEN_COOKIE=1 npm run build)
    fi
    echo "[host] 前端(网关模式): http://127.0.0.1:${local_port}/  （/api 已代理到 8001）"
    cd "$ROOT"
    exec node scripts/host_frontend_gw.mjs
    ;;
  accounts)
    setup_venv
    exec "$PY" scripts/ensure_test_accounts.py
    ;;
  *)
    sed -n '2,22p' "$0"
    ;;
esac
