# StudyAgent — AI Agent 操作合约

本文件适用于整个 `StudyAgent/` 仓库，约束所有 AI 编码助手（Claude Code、Codex CLI/OMX 等）在此项目中的行为准则。

---

## 项目定位

局域网内部署的**高中学科 AI 答疑助手**：

- 采用**苏格拉底"助产术"**教学法：不直接给答案，通过阶段性反问引导学生自主推导
- 硬约束：系统严禁在任何引导阶段直接给出最终答案或标准解，兜底阶段（`fallback_walkthrough`）仍保留最后一步
- 支持千人并发、平板可访问、拒绝闲聊
- LAN 内网部署，无公网暴露

**核心链路**：`话题过滤 → RAG 检索 → 苏格拉底 Prompt → LLM 流式输出 → 输出后校验 → SSE 推送`

---

## 运行环境约束（Docker 优先，最高优先级）

> 本节约束来自云电脑环境说明 `/workspace/ENV_NOTES_FOR_AGENTS.md`（完整排障历史见该文件及 `云电脑公网应用部署指南.md` 第八节起；**该指南第一至七节是旧草稿，含旧组件与旧密码，勿照抄**）。与环境相关的问题以本节为准。

### 两条硬性约定

1. **环境只能用 Docker，尽量少操作真机**。新任务一律优先容器化，**禁止**往宿主机 `apt install` / `npm install -g` 等安装依赖；确需宿主机操作时保持最小化、只读优先。
2. **不改动已有环境配置（冻结基线，只读参考）**。以下内容不得修改、重启、停止或重新部署：
   `/workspace/.cloudstudio`、`start.sh`、`gateway.js`、`rammerhead/config.js`、`webter/`、`sites/`，`/root/gw_password`、`/root/gw_public_host`、`/root/dufs_pwd_hash`，以及现有进程和端口（3000 / 3010 / 3020 / 3100 / 4096 / 8080）。
   原因：这套配置经多轮公网链路排障才稳定，改动易重新 404/502。
   **有新需求时**：在自己的独立目录（如 `/workspace/playground/<任务>/`）用容器起服务，走网关已预留的 `/8000/`~`/10000/` 动态路由，不往 `gateway.js` 加路由、不抢冻结端口；交付时说明新增内容、端口与停止方式。

### 宿主机环境速查

- **运行时**：默认 Node `v22.22.3`（DSH 必须用 nvm 的 `v24.22.3`）；Python `3.11.1`（含 Playwright，浏览器缓存在 `/root/.cache/ms-playwright`）；dufs `0.47.0`、pnpm `12.16.1`、bun `1.5.0`、Git `2.43.0`、fish `/usr/bin/fish`。
- **Docker（实测可用，新任务首选）**：Engine `27.5.1` + Compose `v2.33.0`，无需 sudo；拉镜像、`-p` 映射、`--network host`、`--add-host=host.docker.internal:host-gateway` 均通过。存储驱动为 `vfs`（非 overlay2，优先 `alpine`/`slim` 镜像，`/var/lib/docker` 约 9.3 GB，注意磁盘）。

  ```bash
  docker run --rm -v /workspace/playground/myproj:/app -w /app node:24-alpine npm run build
  # 多服务：在任务目录写 docker-compose.yml，docker compose up -d / down
  ```

- **容器接入网关要点**：端口**只绑 `127.0.0.1`** 且选 8000~10000 未占用端口，经 `/<port>/` 暴露（自动继承密码门）；**不占冻结端口、不 `-p 0.0.0.0` 绕开密码门、不挂 `/root/gw_password` 进容器**；访问宿主用 `--network host` 或 `host-gateway`；任务结束清理容器与自拉的大镜像，避免 `--privileged`。

### 平台侧的坑（最关键）

- **单域名单端口**：一个 runtime 只有一个公网域名，重新发布会覆盖旧服务；隧道只转发 3000，并把 `Host` 改写为 `127.0.0.1`，由网关按路径分发。会话间隔离，发布即公开（靠 `gw_auth` cookie 密码门）。
- **WAF 拦截**：`/etc/*` 等路径 403；公网 `PUT`/`PATCH`/`MKCOL`/`DELETE`/`MOVE`/`CHECKAUTH` 被拦（502）。不要绕过 WAF；dufs 写操作用「浏览器 `POST + X-Method-Override`，网关转回真方法给内网」的合规做法。
- **边缘注入内部头**：`x-ags-internal-port: 3000`、`x-wb-*`、`x-cube-*`、`x-agentwall-*`、`x-stgw-*`、`authorization: Bearer sit_...` 等，可能把上游请求打回本机登录页；`gateway.js` 已做剥离，**保留 `x-forwarded-proto`**（否则公网 https 判断出错触发 `ERR_SSL_PROTOCOL_ERROR`）。
- **边缘把路径里的 `!`→`%21`、`*`→`%2A`**：依赖字面 `!`/`*` 的路径会正则失配导致网关 `404 Not Found`（`text/plain`）。**新增路由避免依赖 `!`/`*` 等特殊字符**。
- **query 可能丢失**：鉴权与关键参数不要只依赖 query。
- **本地验证 ≠ 公网验证**：改动后必须用公网入口 + 真实浏览器（Python Playwright 已装）做端到端验证，确认 4xx/5xx 与页面实际内容。

### 安全与验证

- 这是**公网可访问的 root shell + 文件服务**，拿到链接与密码即有 root 权限，勿外传；**不部署开放式正向/socks5 代理**；不绕过 WAF；不改密码（如确需改动须同步 `/root/gw_password` 与 `/root/dufs_pwd_hash`）。
- **敏感配置在 `/root`（不在 `/workspace`，后者是 dufs 公网服务根目录）**：`/root/gw_password` 统一密码、`/root/gw_public_host` 公网域名、`/root/dufs_pwd_hash` dufs 哈希。需要密码时读取 `/root/gw_password`，**禁止写进代码/文档/日志**。
- 验证顺序：本地 `curl 127.0.0.1:3000/healthz` → 200；拿 cookie 取 `Set-Cookie` 中 `gw_auth` 那行（别误取 `__wb_rsc`）；回归 `/mainport`、`/rh/`、`/term/`、`/files/`、`/oc/`、`/`；`/rh/` 端到端测必应首页与搜索。
- 404 判断：`404 Not Found` + `text/plain` 多为网关路由未命中；HTML 404 多为上游返回或头污染回路由。
- 文件系统：`/root/uploads` 只读、`.codebuddy` 不删、过程文件放 `/root/.codebuddy/artifact/` 并在交付前清理，`/workspace` 只留交付物。

### 与本项目（StudyAgent）的衔接

- 本项目的启动、测试、容器编排（`docker compose`）均应在**容器内/独立任务目录**进行，遵循上面两条硬性约定；不要把 StudyAgent 服务直接常驻宿主机端口或改动冻结基线。
- 需要 Web 访问 StudyAgent 时，用 8000~10000 的空闲端口绑 `127.0.0.1`，经网关 `/<port>/` 路径暴露，不占用 Compose 之外的宿主机端口。

---

## 工作风格

- 优先**最小可逆 diff**，不在任务范围外主动扩大改动
- 复用已有模式，引入新抽象须有明确理由
- 保留现有行为，除非任务明确要求变更
- **绝不静默扩展范围**：PDF 改动不应意外影响 DOCX/TXT 链路，除非明确要求
- 不在 `.omx/plans/` 下的规划文件中做任何修改（只读）

## Codex 自动收尾与恢复规则

- 做完会影响远端部署的后端、前端、配置或路由改动后，默认运行：

  ```bash
  REQUIRE_REMOTE_HEAD_MATCH=1 bash scripts/studyagent_deploy_verify.sh
  ```

  只有远端 159.63 checkout、本机 HEAD、`origin/main`、GitHub `main`、API health、OpenAPI、前端 `/login`、`backend/worker/nginx` 状态都通过后，才能说“部署已验证”。
- 如果只是本机开发自测，才显式使用：

  ```bash
  VERIFY_TARGET=local bash scripts/studyagent_deploy_verify.sh
  ```

- 对话崩溃、上下文丢失或用户说“继续”时，先运行只读恢复现场：

  ```bash
  bash scripts/studyagent_recover_context.sh
  ```

  先看本机 Git、worktree、远端 159.63 checkout、compose 服务、OpenAPI 和前端状态，再决定下一步；不要凭聊天记忆重开任务。

---

## 关键部署事实（容易误判）

- **后端实际用 SQLite（不是 Postgres）**：compose 里 `studyagent-postgres-1` 容器存在且 healthy，但 backend 容器 env `DATABASE_URL=sqlite:////app/data/studyagent.db`。`SQLITE_PATH=data/studyagent.db`。
  - 不要看到 `studyagent-postgres-1` 就按 PG 排查（连接上限、pg_stat_activity、lock 等）。SQLite 走单文件 + 文件锁。
  - `backend/database.py` 是**唯一** `create_engine` 入口。
  - SQLite + SQLAlchemy 仍会报 `QueuePool limit ... reached` 误报，因为 SQLAlchemy 看到 `pool_size>0` 就走 QueuePool 抽象层。
- **项目目录在中文路径下**：`/home/user/文档/trae_projects/StudyAgent/`，不是 `~/Projects/StudyAgent/`。远程 `cd ~/Projects/StudyAgent` 必失败。
- **容器代码挂载宿主机**（`./:/app`），代码改动 `docker compose restart backend` 即可，无需 rebuild。
- **后端 compose 内端口**：8002 → 8000（不是宿主机 8001 直跑那个）。宿主机 8001 是 `uvicorn` 单独起的另一份（dev 用），与容器无关。
- **admin 账户在 DB 里**：id=1 username=`admin`。DB 里**没有** `binyu` 账户，远程 web 登录别用 `SSH 账号密码` 试（SSH 身份与 Web 身份不同；凭据只保存在受控配置中）。

---

## 技术栈速查

| 层次 | 技术 | 版本 |
|---|---|---|
| 后端框架 | FastAPI + uvicorn[standard] | 0.116.1 / 0.35.0 |
| ORM / 迁移 | SQLAlchemy 2.0 + Alembic | 2.0.43 / 1.16.5 |
| 向量数据库 | ChromaDB | 1.0.20 |
| LLM 接入 | httpx AsyncClient（OpenAI 兼容） | 0.28.1 |
| 缓存 / 限流 | Redis（回退：进程内存） | 6.4.0 |
| 异步任务 | Celery + Redis broker | 5.5.3 |
| Embedding | sentence-transformers（bge-m3，CUDA/CPU 自动） | 5.1.1 |
| PDF 解析 | pypdf / PyMuPDF / pdfplumber（legacy）或 MinerU（GPU） | — |
| 前端 | Vue 3 + Vite + Element Plus + Pinia | npm |
| 监控 | Prometheus + Grafana | — |
| 测试 | pytest | 8.4.2 |
| 压测 | Locust | 2.37.14 |

**LLM Provider**：主 MiniMax（`MiniMax-M2.7-highspeed`），备 通义千问（`qwen-plus`）；均为 OpenAI 兼容接口，可通过环境变量切换到 DeepSeek。

---

## 目录结构

```
backend/
  main.py                    # FastAPI app、lifespan、中间件注册
  dependencies.py            # JWT 依赖注入（CurrentStudent/Teacher/Admin）
  models/
    user.py                  # User, Classroom, UserRole, teacher_classes
    conversation.py          # Conversation, Message, GuidanceStage, MessageRole
    knowledge.py             # KnowledgeDocument, KnowledgeChunk, ImportTask
    agent_config.py          # AgentConfig（版本化提示词）
    audit_log.py             # AuditLog
    schemas.py               # 30+ Pydantic request/response schema
  routers/
    auth.py                  # /api/auth — 登录、刷新、登出、改密
    chat.py                  # /api/chat — SSE 流式答疑、历史、题目推荐
    knowledge.py             # /api/knowledge — 文档上传、导入任务、切块预览
    stats.py                 # /api/stats — 全校/班级/学生画像统计
    agent_config.py          # /api/agent-config — 版本管理、激活、对比
    admin.py                 # /api/admin — 用户管理、批量导入、审计日志
  services/
    auth_service.py          # JWT family、bcrypt、登录限速、token 黑名单
    llm_service.py           # LLM 双 provider + 熔断 + ThinkingContentFilter
    rag_service.py           # RAG 核心：解析、切分、检索、题目推荐（~700行）
    socratic_service.py      # 苏格拉底三阶段状态机、Prompt 构建
    filter_service.py        # 三层话题过滤（黑名单/白名单/输出校验）
    embed_service.py         # sentence-transformers，hash-fallback
    vector_store_service.py  # ChromaDB 按学科分 Collection
    store_service.py         # BaseStore → RedisStore / MemoryStore
    queue_service.py         # asyncio Semaphore 请求排队（max=20，等待上限=200）
    question_cache_service.py# 热点问题缓存（SHA-256 key，TTL=30min）
    request_replay_service.py# SSE 断连幂等重放（request_id）
    stats_service.py         # 统计聚合（按角色 scope）
    metrics_service.py       # 15+ Prometheus 指标
    audit_service.py         # 审计日志写入
    mineru_service.py        # MinerU PDF 解析（子进程，GPU preflight）
    pdf_parse_bridge.py      # MinerU → 标准 PDFParseResult 转换
    gpu_runtime.py           # CUDA 可用性检测
    question_bank_post_processor.py  # 题库题号识别、答案配对
  tasks/
    celery_app.py            # Celery 配置（broker=Redis DB1，result=Redis DB2）
    ingest.py                # 文档导入 Pipeline（解析→切分→Embedding→ChromaDB）
tests/
  test_filter.py             # 话题过滤（50+ 对抗用例）
  test_socratic.py           # 苏格拉底引导阶段
  test_rag.py                # RAG 检索（核心回归）
  test_ingest.py             # 导入 pipeline 回归
  test_mineru_service.py     # MinerU 解析回归
  test_llm_service.py        # LLM 服务（ThinkingContentFilter 等）
  test_chat_stream.py        # SSE 流式聊天
  test_store.py              # MemoryStore / RedisStore
  test_admin_stats.py        # 统计 API
  test_knowledge_management.py
  test_conversation_topic.py
  test_celery_app.py
  test_observability.py
  test_security.py
  test_gpu_runtime.py
  adversarial_cases.json     # 对抗测试集
frontend/src/
  views/                     # Login, StudentChat, AdminDashboard, KnowledgeManage,
                             # AuditLogs, AgentConfig, UserManage（共7页面）
  utils/api.ts               # axios 封装 + streamChat() SSE + request_id 幂等
  utils/richText.ts          # Markdown + KaTeX 渲染（$...$ / $$...$$ / \(...\)）
  utils/authSession.ts       # localStorage token 读写
  stores/auth.ts             # Pinia：accessToken / refreshToken / user
  router/index.ts            # 路由（含 requiresAuth 守卫、角色权限）
```

---

## 关键文件与归属

| 文件 | 职责 | 注意事项 |
|---|---|---|
| `backend/services/rag_service.py` | chunk 构建、RAG 检索、元数据塑形 | 不要把它变成全局文本清洗器 |
| `backend/services/pdf_parse_bridge.py` | PDF 结构化 block → chunk 转换 | PDF-only 清洗逻辑的首选位置 |
| `backend/services/mineru_service.py` | MinerU 解析归一化与解析元数据 | 子进程调用，注意超时/GPU 依赖 |
| `backend/services/socratic_service.py` | 苏格拉底三阶段 Prompt 构建 | 引导参数来自 AgentConfig，不要硬编码 |
| `backend/services/filter_service.py` | 三层过滤守卫 + 输出校验 | 改动须过对抗测试集 |
| `backend/tasks/ingest.py` | 文档导入 pipeline + Celery 任务 | 回退模式（无 Celery）走 BackgroundTasks |
| `backend/models/schemas.py` | 全部 Pydantic Schema | 修改时同步更新前端调用侧 |
| `tests/test_rag.py` | RAG / PDF 行为主要回归覆盖 | RAG 改动后必须过此文件 |
| `tests/adversarial_cases.json` | 过滤对抗用例（50+） | 过滤改动后必须验证 |
| `.omx/plans/*.md` | OMX 规划文档 | **只读**，不可修改 |

---

## 测试命令

**必须使用项目 venv**，不要假设 `python` / `pytest` 在 PATH 中：

```bash
# 全量测试
.venv/bin/python -m pytest -q

# RAG / 导入 / MinerU 回归（PDF 改动后必须执行）
.venv/bin/python -m pytest tests/test_rag.py -q
.venv/bin/python -m pytest tests/test_ingest.py tests/test_mineru_service.py -q

# 过滤对抗测试（filter/socratic 改动后必须执行）
.venv/bin/python -m pytest tests/test_filter.py tests/test_socratic.py -q

# 编译检查（全量静态语法验证）
.venv/bin/python -m compileall backend tests locustfile.py

# 单测文件快速运行示例
.venv/bin/python -m pytest tests/test_security.py -v
```

---

## 本地开发启动（宿主机直跑：0 容器 0 镜像，抗沙箱重置首选）

> 沙箱每 ~30 分钟重置并清空 `/var/lib/docker`，Docker 路径每次都要重拉镜像+重建（重负载、易再触发重置）。
> 此方案全部落在 `/workspace` 磁盘（重置不丢），**无 Docker 配额问题**；Docker 方案保留作备选（见下节）。

```bash
bash scripts/host_dev.sh setup        # 首次：装 .venv（幂等；pip 缓存在 /workspace，重置后重装很快）
bash scripts/host_dev.sh backend      # 后端 http://127.0.0.1:8001/health（另一终端或 nohup）
bash scripts/host_dev.sh frontend-gw  # 前端（网关子路径模式，见下）http://127.0.0.1:8098/
bash scripts/host_dev.sh accounts     # 测试账户令牌（admin/student，见下文）
```

**网关子路径模式（frontend-gw，本机对外访问必用）**：网关按 `/<端口>/` 分发时会剥前缀，
vite 默认根绝对路径的资源引用会绕过前缀导致 404 空白页。frontend-gw 以 `VITE_PUBLIC_BASE=/8098/`
构建 dist（产物 URL 全带 `/8098/` 前缀，浏览器→网关剥前缀→按裸路径响应，闭环），
用 `scripts/host_frontend_gw.mjs`（零依赖 node 静态服务器）托管 dist + 代理 `/api` → 8001（SSE 流式直通）。
公网访问 `https://<域名>/8098/`。改前端后重建：`REBUILD_FRONT=1 bash scripts/host_dev.sh frontend-gw`。
本机纯 localhost 调试仍可用 `bash scripts/host_dev.sh frontend`（vite dev，5173 代理能力同）。

**页面登录（无需 DevTools）**：`host_dev.sh backend` 已设 `LOCAL_PASSWORD_LOGIN_ENABLED=1`，
登录页出现「临时登录」表单，直接用 `admin / TestAdmin-2026!` 或 `student / TestStudent-2026!` 登录
（端点 `/api/auth/local/login`，仅在开关开启时可用；默认/远端一律 403，原行为不变）。
无开关环境仍用令牌注入：`bash scripts/host_dev.sh accounts` 取令牌 → localStorage 三件套。

零容器原理（已在 `scripts/host_dev.sh` 内以进程级环境变量实现，不改 `.env`、不影响 Docker 用法）：
SQLite 路径覆盖为仓库 `data/`（`.env` 的 `DATABASE_URL` 是容器路径 `/app/data`，宿主机不可用）；
`CHROMADB_MODE=persistent` 内嵌 ChromaDB；Redis 用不可达地址 → `store_service` 回退 MemoryStore；
vite dev 自带 `/api` 代理顶替 nginx。沙箱重置后恢复 = 重跑 backend/frontend 两条命令 + accounts 脚本。

坑：前端端口用 `FRONT_PORT` 变量（不要用 `PORT`，平台环境已导出 `PORT=3000` 会误占冻结网关端口）。

## 本地开发启动（云电脑 Docker 本机预装版，首选）

> 本机已准备好「依赖预装进镜像」的启动方案，日常**裸敲 `docker compose` 即可**（`.env` 已固化 `COMPOSE_FILE=docker-compose.yml:docker-compose.local.yml`）。

```bash
# 启动全部服务（镜像已构建好，秒级；首次构建约 10 分钟走 backend/Dockerfile.local）
# 注意：Docker 配额 9.8G（独立于 115G 数据盘），且 vfs 驱动下容器启动会深拷镜像 rootfs，
# 全家桶必爆配额。本机默认不起 postgres（backend 用 SQLite）/prometheus/grafana：
docker compose up -d backend redis chromadb nginx
# 文档导入 worker（多占 ~0.9G，配额富余时）：docker compose up -d worker
# 监控（多占 ~0.7G，配额富余时）：docker compose up -d prometheus

# 创建测试账户并打印登录令牌（幂等，重复执行换新令牌并吊销旧的）
docker compose exec backend python scripts/ensure_test_accounts.py

# 前端入口： http://127.0.0.1:8098/studyagent/login
# 健康检查： curl -fsS http://127.0.0.1:8098/health

# 停止 / 清数据卷
docker compose down          # 数据保留在 ./data/
docker compose down -v       # 连卷一起清

# 改代码后：
#   backend 热更（--reload）：
docker compose -f docker-compose.yml -f docker-compose.local.yml -f docker-compose.dev.yml up -d backend worker
#   前端静态页（nginx 模式需重建）：
docker compose build nginx && docker compose up -d nginx
#   依赖变更（requirements*.txt 改动才需要）：
docker compose build backend worker && docker compose up -d
```

本机启动方案要点（改动这些文件前先读懂）：

| 文件 | 作用 |
|---|---|
| `.env` | 本机配置：JWT 密钥、SQLite、`PDF_PARSER_BACKEND=legacy`（无 GPU）、`EMBEDDING_BACKEND=hash-fallback`、`COMPOSE_FILE` 固化。已被 `.gitignore` 排除 |
| `docker-compose.local.yml` | 本机适配层：去 GPU（`gpus: []`）、端口 `!override`（前端 **8098**、Prometheus 9091、Grafana 9101；8080/3000/9090 被冻结基线占用）、精简挂载 |
| `backend/Dockerfile.local` + `backend/requirements.local.txt` | 无 GPU 精简依赖（去掉 torch/paddle/sentence-transformers/MinerU，构建 10 分钟、镜像 818MB）。代码对三者均有 ImportError 降级路径 |
| `scripts/ensure_test_accounts.py` | 测试账户 `admin` / `student` + OIDC 通道签发令牌（见下） |

已知降级（本机无 GPU，链路完整但召回质量下降）：PDF 解析走 legacy（pypdf/PyMuPDF/pdfplumber）、Embedding 走 hash-fallback、拍照 OCR 走 LLM（`CHAT_IMAGE_OCR_BACKEND=llm`）。LLM API Key 在 `.env` 留空位，填上 MiniMax/Qwen Key 答疑才可用。

### 本机 Docker 已知坑（2026-12-28 实测）

| 坑 | 现象 | 对策 |
|---|---|---|
| **沙箱重置清空 Docker** | `uptime` 变短；`docker images` 全空、`/var/lib/docker` 只剩 ~3M。磁盘文件（代码/`.env`/脚本）不受影响 | 每次新会话跑 `bash scripts/docker_restore.sh`（幂等、可断点续跑；`backend`/`nginx` 参数可单独重建某个镜像） |
| **构建负载触发沙箱回收** | 构建进行中（尤其 pip install / 前端 npm build）整个环境被平台重建，表现为「构建被强杀」 | 用恢复脚本小步快跑，不要一次 `docker compose build` 全部；中断后直接重跑，已完成的步骤自动跳过 |
| **vfs 驱动：镜像 -init 快照 + 容器深拷 rootfs（最关键）** | 镜像 nominal 4.5G 时起容器爆 `no space left`：vfs 下镜像本身有 `-init` 快照（≈2×nominal），**每个容器启动再把 rootfs 深拷一份**。实测 backend(818M)+worker+chromadb(569M) 全家桶=9.7G≈配额上限 | 9.8G 装不下全家桶。恢复脚本已裁剪：默认不拉 postgres、不起 worker（文档导入走 BackgroundTasks 回退）/prometheus/grafana；构建完删基础镜像腾 ~1G。预算公式：Σ(镜像 nominal ×2) + Σ(每容器 rootfs 拷贝) |
| **配额爆满连 rmi 都失败** | `df -h /var/lib/docker` 100%，`docker rmi` 报 `no space left`（删镜像也要写元数据） | `docker builder prune --all --force` 先清构建缓存；不行再 `docker rmi` 大镜像（backend/worker/chromadb） |
| **镜像别名占双份** | `docker.m.daocloud.io/xxx` pull 后 tag 回原名，两个名字各占一份 vfs | 拉完立即 `docker rmi docker.m.daocloud.io/<镜像>` 释放别名（恢复脚本已内置） |

**公网 Authorization 头污染坑（2026-12-28 实测，最隐蔽）**：平台边缘会改写/替换
`Authorization` 头（`Bearer sit_...`），浏览器真实 JWT 到不了后端。表现为：公网访问时
`POST /auth/local/login`、`/auth/refresh`（token 在 body）正常，但一切**靠 Authorization 头鉴权**
的请求（`GET /auth/me`）恒 401，连刚轮换的新令牌也 401；本机直访同令牌 200。
对策（已内置）：frontend-gw 模式以 `VITE_TOKEN_COOKIE=1` 构建，前端把令牌同步写
`studyagent-token` cookie，`scripts/host_frontend_gw.mjs` 代理时把 cookie 令牌提升回
`Authorization` 头再转后端（cookie 不被边缘碰）。远端/生产构建不开此开关，行为不变。
另：测试账户登录会吊销同账户旧令牌家族——多端/多人用同一账户会互相顶下线，属安全机制非 bug。

排查顺序：环境「卡死/消失」时先看 `uptime`（是否刚重置）→ `df -h /var/lib/docker`（是否配额爆满）→ `docker system df`（层数据在哪），再决定是重跑恢复脚本还是清缓存。

### 本机测试账户（本地密码登录已被代码禁用，用令牌）

- 账户：`admin`（admin，管理端全部页面）/ `student`（student，高二1班，学号 20990001）
- 密码：`TestAdmin-2026!` / `TestStudent-2026!`。**页面登录仅在本机开关开启时可用**
  （`host_dev.sh backend` 已设 `LOCAL_PASSWORD_LOGIN_ENABLED=1`，登录页有「临时登录」表单）；
  Docker/远端该开关默认关闭，`/api/auth/student|staff|local/login` 一律 403，账户体系仍走 OIDC/令牌注入
- 登录方式：脚本打印真实令牌，浏览器 Console 注入：

  ```js
  localStorage.setItem('studyagent-access-token',  '<access_token>');
  localStorage.setItem('studyagent-refresh-token', '<refresh_token>');
  localStorage.setItem('studyagent-login-generation', 'manual');
  location.href = '/student';   // 学生端；管理端 '/admin'
  ```

- 令牌有效期 access 30 分钟 / refresh 7 天；过期重跑脚本换新（旧 token family 自动吊销）
- 镜像源注意：Docker Hub 直连常 TLS 超时，用 `docker pull docker.m.daocloud.io/<镜像>` 后 `docker tag` 回原名

---

## 本地开发启动（旧版参考：宿主机直跑）

```bash
# 后端（宿主机直接运行）
source .venv/bin/activate
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8001

# 前端
cd frontend && npm run dev

# Celery Worker（可选，文档导入用）
celery -A backend.tasks.celery_app.celery_app worker -l info

# 容器化热更新开发（挂载宿主机代码，backend --reload）
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d backend worker redis postgres chromadb frontend-dev
```

健康检查：`curl -fsS http://127.0.0.1:8001/health`

---

## Docker / 部署（远端 159.63 生产环境）

> 本机（云电脑）启动方式见上文「本地开发启动（云电脑 Docker 本机预装版）」；本节是远端生产部署口径。

```bash
# 完整构建（发布验证 / 联调验收）
docker compose up -d --build

# 代码变更后快速重启（无需重新构建镜像）
sg docker -c '/usr/bin/docker compose restart backend worker nginx'

# 健康验证
sg docker -c '/usr/bin/docker compose ps'
curl -fsS http://127.0.0.1:8002/health
```

- 默认访问地址：`http://127.0.0.1:8080/login`（Compose 模式，Nginx 8080）
- 宿主机直跑地址：`http://127.0.0.1:8001`
- 后端 Compose 内暴露端口：`8002 → 8000`
- `backend` 和 `worker` 均挂载宿主机代码（`/app`），**代码改动只需 restart，无需重建**
- GPU 场景：backend / worker 配置了 `gpus: all`（MinerU + CUDA Embedding）

---

## 环境变量关键项

```bash
# LLM Provider
LLM_PRIMARY_BASE_URL=https://api.minimax.chat/v1
LLM_PRIMARY_MODEL=MiniMax-M2.7-highspeed
LLM_FALLBACK_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_FALLBACK_MODEL=qwen-plus

# PDF 解析后端（legacy / mineru）
PDF_PARSER_BACKEND=mineru
MINERU_PYTHON_BIN=/tmp/mineru-venv/bin/python
MINERU_REQUIRE_GPU_PROOF=true

# Embedding
EMBEDDING_DEVICE=auto          # auto → CUDA / CPU 自动
EMBEDDING_MODEL=BAAI/bge-m3

# Redis
REDIS_URL=redis://127.0.0.1:6379/0   # 宿主机直跑
# REDIS_URL=redis://redis:6379/0      # Compose 内

# ChromaDB
CHROMADB_PATH=./data/chromadb        # 持久化模式
# CHROMADB_HTTP_HOST=chromadb        # HTTP 模式（Compose）
```

---

## PDF 改动优先级规则

PDF 解析路径有项目级约束，违反会导致回归失败：

1. **PDF-only 结构清洗优先放在** `pdf_parse_bridge.py`，不要堆入 `rag_service._normalize_pdf_text()`
2. **重复套头抑制**需满足全部条件：同文档内重复 + 页边位置证据 + 不是标题/受保护结构
3. **表格内容**：格式降级可接受，内容不可丢弃
4. **改动后须提供**：定向回归 + 宽泛回归 + compile 检查 + （如有）容器重启验证

非 PDF 路径（DOCX / TXT / MD）改动不应受 PDF 约束，但需独立回归验证。

---

## RAG / 知识库优先级

1. **RAG 正确性 > 代码美观**：检索质量提升比 chunk 文本格式更重要
2. **保留结构性内容**：章节标题、图表说明、实验步骤、表格单元格
3. **不确定时保留**：看起来有噪音的内容，不确定就保留
4. **优先文档内证据**：频率、页面位置、block 类型优于硬编码书名/出版社

---

## 安全约束（不可破坏）

| 约束 | 位置 |
|---|---|
| 三层话题过滤（输入黑名单 / 学科白名单 / 输出校验） | `filter_service.py` |
| 苏格拉底三阶段，兜底阶段不给最终答案 | `socratic_service.py` |
| JWT token family，重放攻击自动撤销全家族 | `auth_service.py` |
| 登录失败 5 次锁定 15 分钟 | `auth_service.py` |
| 文件上传白名单扩展名 + MIME 双校验 + 50MB 限制 | `knowledge.py` router |
| 资产路径遍历防护（`resolve()` 限制在 asset_dir 内） | `knowledge.py` router |
| 密码修改后全量 token 失效（`password_changed_at`） | `auth_service.py` |

**严禁**：任何形式的直接给答案输出，包括 `validate_answer()` 后校验识别的 5 类模式。

---

## 苏格拉底引导阶段说明

代码中 `GuidanceStage` 枚举控制三个阶段，修改引导逻辑时必须理解：

| 阶段 | 触发条件 | 策略 |
|---|---|---|
| `initial_guidance` | 对话轮次 = 0 | 反问，不给任何提示 |
| `scaffold_hint` | 轮次 1–2 | 适度支架提示，不直接给解题步骤 |
| `fallback_walkthrough` | 轮次 ≥ 3（可配） | 分步解析，**保留最后一步由学生完成** |

引导参数（`fallback_after_turns`、`max_guidance_turns`）来自 `AgentConfig.guidance_params`，不要硬编码。

---

## Git / Commit 规范（Lore 协议）

每次 commit 应遵循 Lore 格式——以"为什么"开头，而非"做了什么"：

```
<intent line: 说明为何做此改动，而非改了什么>

<body: 背景约束与方案选择理由>

Constraint: <外部约束>
Rejected: <被否定的方案> | <原因>
Confidence: <low|medium|high>
Scope-risk: <narrow|moderate|broad>
Directive: <给未来改动者的警告>
Tested: <验证内容>
Not-tested: <已知覆盖盲点>
```

- 只写有价值的 trailer，不强制所有字段
- 仅提交任务相关文件，不提交 `.omx/` 运行时状态（除非任务明确要求）

---

## 压测

```bash
source .venv/bin/activate
python scripts/ensure_loadtest_student.py
locust -f locustfile.py --host http://127.0.0.1:8001 --headless -u 2 -r 1 -t 20s
```

SLO 基线与口径见 `monitoring/SLO_BASELINE.md`。

---

## 常见反模式（避免）

- 无回归测试地做大范围 cleanup / refactor
- 以书名或出版社名硬编码为主要过滤机制
- 仅靠 LLM "忽略"噪音，而不改进上游检索
- 在不了解上下文的情况下添加新依赖
- 在任务范围外静默修改行为
- 声明完成但未提供工具验证证据

---

## 参考文档

| 文档 | 内容 |
|---|---|
| `docs/ROADMAP.md` | **当前有效路线图**（阶段状态 / 超计划交付 / 下一步排期） |
| `docs/archived/DEVELOPMENT_PLAN.md` | 原始规划与功能边界（已归档） |
| `docs/archived/IMPLEMENTATION_ROADMAP.md` | 原推进阶段与验收标准（已归档，被 docs/ROADMAP.md 取代） |
| `DEPLOYMENT_RUNBOOK.md` | 部署运行手册（启动/验收/巡检/回滚） |
| `DEVELOPMENT_WORKFLOW.md` | 日常开发工作流 |
| `docs/archived/QUESTION_BANK_PLAN.md` | 题库功能扩展规划（已归档） |
| `docs/archived/QUESTION_BANK_RECOMMENDATION_PHASE1.md` | 题目推荐 Phase 1 PRD 与验证口径（已归档） |
| `docs/archived/P0_端到端联调与真机平板测试手把手指南.md` | 真机平板联调指南（已归档） |
| `monitoring/SLO_BASELINE.md` | 压测 SLO 基线 |
| `.omx/plans/` | OMX 规划文档（**只读**） |
