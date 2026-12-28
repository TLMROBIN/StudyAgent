#!/usr/bin/env bash
# 一键恢复 StudyAgent 本机 Docker 环境（幂等，可重复执行）。
#
# 为什么需要它：云电脑沙箱会话重启时会清空 /var/lib/docker（镜像/容器/卷全部丢失），
# 但磁盘文件保留。每次新会话跑一遍本脚本即可恢复全部镜像并启动服务。
#
# 已知坑（2026-12-28 实测）：
#   1) 构建负载过高时平台可能回收沙箱（uptime 变短即发生过）→ 本脚本小步快跑、
#      每步幂等，中断后直接重跑，已完成的步骤自动跳过。
#   2) vfs 存储驱动：镜像自身有 -init 快照（≈2×nominal），**容器启动再深拷一份 rootfs**。
#      实测：backend(818M)+worker+chromadb(569M) 全家桶 = 9.7G ≈ 9.8G 配额，必爆。
#      → 默认不拉 postgres（SQLite 直用）、不起 prometheus/grafana，也**不起 worker**
#      （Celery 仅用于文档导入，无 worker 时后端自动走 BackgroundTasks 回退，链路完整）。
#
# 用法：
#   bash scripts/docker_restore.sh              # 恢复镜像 + 启动核心服务（backend redis chromadb nginx）
#   bash scripts/docker_restore.sh --images     # 只恢复镜像，不启动
#   bash scripts/docker_restore.sh --worker     # 额外启动 worker（配额富余时；再加 ~0.9G）
#   bash scripts/docker_restore.sh --monitoring # 额外启动 prometheus（配额富余时再用）
#   bash scripts/docker_restore.sh backend      # 只构建单个业务镜像（断点续跑/改依赖后重建用）
#   bash scripts/docker_restore.sh nginx        # 改前端后重建前端镜像
#
# 前提：COMPOSE_FILE 已在 .env 固化；基础镜像走 daocloud 源（Docker Hub 直连常超时）。
set -euo pipefail
cd "$(dirname "$0")/.."

MIRROR="docker.m.daocloud.io"
ONLY="${1:-}"

log() { echo "[restore] $*"; }

# ensure_base <name:tag>：缺则从镜像源拉取并 tag 回原名（别名立即删，省配额）
ensure_base() {
  local img="$1"
  docker image inspect "$img" > /dev/null 2>&1 && return 0
  log "  拉取基础镜像: $MIRROR/$img"
  docker pull "$MIRROR/$img" > /dev/null
  docker tag "$MIRROR/$img" "$img"
  docker rmi "$MIRROR/$img" > /dev/null
}

# 1) 核心基础镜像（postgres/prometheus/grafana 本机默认不装：SQLite 直用 + 9.8G 配额）
core_images=(
  "library/python:3.12-slim"
  "library/node:22-alpine"
  "library/nginx:1.27-alpine"
  "library/redis:7-alpine"
  "chromadb/chroma:1.0.20"
)

if [[ -z "$ONLY" || "$ONLY" == --images ]]; then
  log "步骤 1/3：拉取核心基础镜像（已有则跳过）..."
  for img in "${core_images[@]}"; do ensure_base "$img"; done
  log "基础镜像就绪：$(docker images --format '{{.Repository}}:{{.Tag}}' | grep -v studyagent | wc -l) 个"
fi

# 2) 业务镜像（backend 复用给 worker；vfs 下 nginx 前端构建最重，放最后）
if [[ -z "$ONLY" || "$ONLY" == --images || "$ONLY" == backend || "$ONLY" == worker ]]; then
  log "步骤 2/3：构建业务镜像（backend 复用给 worker，约 3~5 分钟）..."
  ensure_base "library/python:3.12-slim"
  if docker image inspect studyagent-backend:latest > /dev/null 2>&1; then
    log "  已存在: studyagent-backend（跳过构建）"
  else
    docker compose build backend
    docker tag studyagent-backend:latest studyagent-worker:latest 2>/dev/null || true
  fi
  docker image inspect studyagent-worker:latest > /dev/null 2>&1 || docker tag studyagent-backend:latest studyagent-worker:latest
fi
if [[ -z "$ONLY" || "$ONLY" == --images || "$ONLY" == nginx ]]; then
  ensure_base "library/node:22-alpine"
  ensure_base "library/nginx:1.27-alpine"
  if docker image inspect studyagent-nginx:latest > /dev/null 2>&1; then
    log "  已存在: studyagent-nginx（跳过构建）"
  else
    docker compose build nginx
  fi
fi

if [[ -z "$ONLY" || "$ONLY" == --images ]]; then
  docker images --format '{{.Repository}}:{{.Tag}}\t{{.Size}}' | sort
  log "Docker 配额使用：$(df -h /var/lib/docker | tail -1 | awk '{print $3" / "$2" ("$5")"}')"
fi
if [[ "$ONLY" == --images ]]; then
  log "仅镜像模式，跳过启动。"
  exit 0
fi

if [[ "$ONLY" == --monitoring ]]; then
  log "启动 prometheus（配额富余时使用）..."
  ensure_base "prom/prometheus:v3.5.0"
  docker compose up -d prometheus
  docker compose ps
  exit 0
fi

# 3) 启动。默认不含 worker/postgres/prometheus/grafana：
#    vfs 下镜像有 -init 快照（≈2×nominal）+ 每容器启动深拷 rootfs，全家桶必爆 9.8G（见文件头）。
log "释放基础镜像层（构建完成后 vfs 已有独立拷贝，给容器腾 ~1G）..."
for img in library/python:3.12-slim library/node:22-alpine library/nginx:1.27-alpine; do
  docker image inspect "$img" > /dev/null 2>&1 && docker rmi "$img" > /dev/null || true
done

ensure_base "library/redis:7-alpine"
ensure_base "chromadb/chroma:1.0.20"

if [[ "$ONLY" == --worker ]]; then
  log "启动 worker（含 backend redis chromadb nginx；配额富余时使用，多占 ~0.9G）..."
  docker compose up -d backend worker redis chromadb nginx
  docker compose ps
  exit 0
fi

log "启动核心服务（backend redis chromadb nginx；不含 worker/postgres/prometheus/grafana）..."
mkdir -p data
docker compose up -d backend redis chromadb nginx
docker compose ps
log "Docker 配额使用：$(df -h /var/lib/docker | tail -1 | awk '{print $3" / "$2" ("$5")"}')"
log "完成。前端: http://127.0.0.1:8098/studyagent/login  健康检查: curl -fsS http://127.0.0.1:8098/health"
log "测试账户令牌: docker compose exec backend python scripts/ensure_test_accounts.py"
