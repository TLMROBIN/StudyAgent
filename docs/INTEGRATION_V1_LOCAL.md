# StudyAgent 三端互通 v1.4.1 本地联调

本页仅记录 SA 的隔离环境操作。契约以《三项目教学闭环互通架构升级方案》v1.4.1 第 1–9 节为准。不要在此工作树放生产数据库、学生材料、生产密钥或校园目录导出。

## 启动回环服务

从当前子工作树根目录执行。脚本设置 PYTHONPATH，使用主项目提供的 Python 解释器。在隔离环境同时运行多仓时，先把两份临时配对密钥通过环境变量分别提供给调用两端。不要打印或提交密钥。

```bash
PYTHONPATH=. /Users/binyu/Projects/StudyAgent/.venv/bin/python -c 'import backend; print(backend.__file__)'
bash scripts/start_integration_v1_local.sh
# 在另一个本地终端
curl -fsS http://127.0.0.1:18002/health
```

每次启动在 `${TMPDIR:-/tmp}/studyagent-wave4.XXXXXXXX` 创建合成 SQLite、Chroma、附件、任务和话题审计目录。脚本默认将 `TOPIC_DECISION_AUDIT_DIR` 指向该次运行的 `topic-decisions/`。未使用脚本且未设置此变量时仍写入 `data/topic-decisions/`。脚本为每次运行生成独立 JWT 密钥、管理员口令、Redis 前缀及本地 PRF 密钥。重复运行会建立全新环境，无需接入原有数据库。默认 Redis 为回环 19876 端口，无服务时原项目回退到单进程内存。需要独立 Redis 时可在第一终端运行下面两行，第二终端运行第三行。

```bash
redis_run="$(mktemp -d "${TMPDIR:-/tmp}/wave4-redis.XXXXXXXX")"
redis-server --bind 127.0.0.1 --port 19877 --dir "$redis_run" --save ''
REDIS_URL=redis://127.0.0.1:19877/0 bash scripts/start_integration_v1_local.sh
```

健康检查确认 `status=ok`，启用 Redis 时还应看到 `store.backend=redis`。启动脚本覆盖外部模型入口、关闭远程模型下载，默认使用 hash 降级。它不提供真实 IdP、LLM、题库、动画或网关。联调方需分别启动假源和统一反代。

| 项目 | 默认值或设置 |
|---|---|
| 浏览器公共入口 | `INTEGRATION_PUBLIC_ORIGIN=http://127.0.0.1:18080`，页面路径 `/studyagent/student` |
| SA 后端 | `http://127.0.0.1:18002`，浏览器代理去掉 `/studyagent`，内部签名请求直连后端无前缀 |
| 两端地址 | `INTEGRATION_HSP_BASE_URL=http://127.0.0.1:18765` 和 `INTEGRATION_EDUSIMU_BASE_URL=http://127.0.0.1:18000` |
| OIDC | `OIDC_ISSUER=http://127.0.0.1:18088/auth/realms/school-platform`，client 为 studyagent，回调为公共入口加 `/studyagent/api/auth/oidc/callback` |
| 校园入口 | `CAMPUS_SSO_TOKEN_URL=http://127.0.0.1:18088/getTokenInfo`，项目 studyagent，校园 scid 为 school1 |
| 合成身份 | 部署校标 demo，两位学生的本地 ID 为 1、2，用户名 user1、user2，OIDC sub 为 s1、s2，校园 external_id 为 ext1、ext2，number 为 S001、S002 |
| 临时密钥 | `INTEGRATION_HSP_STUDYAGENT_KEY` 与 `INTEGRATION_EDUSIMU_STUDYAGENT_KEY` 每对各持独立 32 字节随机值，base64url 无填充。可显式设置独立的 `INTEGRATION_LOCAL_KEY`。缺少配对密钥时相应链路关闭 |
| 测试开关 | 启动脚本默认允许全部合成学生，开启新票及回执。校园免登与向量推荐分别用 `INTEGRATION_CAMPUS_BRIDGE_ENABLED=1`、`INTEGRATION_RECOMMENDATIONS_ENABLED=1` 显式打开。正常应用各开关默认关闭 |

受信入口应丢弃浏览器提供的入口头，并根据实际接入链路覆盖 `X-StudyAgent-Entry` 为 `gateway` 或 `direct`。只有前者可桥接。直达读取需另配 `INTEGRATION_DIRECT_ORIGIN`。写请求必须来自公共入口并携带精确的公共 Origin。所有方法均拒绝重复来源头或与同源冲突的 Fetch Metadata。缺少两种来源头的读取还要求可信入口、与公共入口完全相同的 Host（含端口）、唯一应用头及有效学生会话。网关应原样保留公共 Host。保留多条 Set-Cookie 的 Path。禁止向公共路径代理 `/api/internal/` 及其别名。后端内部路径只接回环 TCP 对端，外部受限监听应在同一网络命名空间终止并经回环转发，不能使用 XFF 或业务 Nginx 冒充内部请求。回环 HTTP 仅用于上述隔离测试，必须同时启用专用开关并列出精确监听与目标 origin。

## 存储与回归

先确认实际数据库指向合成路径。以下独立脚本负责 A、A2、D、E 的 14 张表，父表由原启动流程负责。代次重放、同名异构回滚、存量行保留和并发消费见 `tests/test_integration_v1.py`。

单次免登在写入会话存储前登记 `integration_family_cleanup`。只有同一存储作用域、同一用户的 `confirmed` 记录且无撤销标记、仍为当前 family 时，访问和刷新凭据才可用。迁移前未结的登记保留为 `pending`，没有确认记录的旧免登凭据需要重新登录。回执循环每 15 秒按存储类型和前缀重试失败清理，回执开关关闭时仍会运行。预留期为 120 秒。超期后拒绝发布，清理先在会话存储标记并撤销指定 family，再把登记改为 `revoked`。终态记录保留一个刷新周期，清理不会重签票据。设置 `STUDYAGENT_TEST_REDIS_URL` 指向独立测试实例可同时核验内存和 Redis 的原子操作。

```bash
sandbox="$(mktemp -d "${TMPDIR:-/tmp}/sa-migrate.XXXXXXXX")"
export TOPIC_DECISION_AUDIT_DIR="$sandbox/topic-decisions"
for pass in 1 2; do
  SQLITE_PATH="$sandbox/test.db" DATABASE_URL="sqlite:///$sandbox/test.db" PYTHONPATH=. /Users/binyu/Projects/StudyAgent/.venv/bin/python scripts/migrate_integration_v1.py
done
PYTHONPATH=. /Users/binyu/Projects/StudyAgent/.venv/bin/python -m pytest -q tests/test_integration_v1.py tests/test_filter.py tests/test_socratic.py
PYTHONPATH=. /Users/binyu/Projects/StudyAgent/.venv/bin/python scripts/calibrate_integration_v1.py
```

题库和动画分别按章节门禁、余弦探针与原服务重验选取。校准脚本默认只跑两组合成边界样本，输出 `production_calibrated=false`。测试可用 0.85 和 0.82 分别验证题目与动画的等号及上下 0.001。未做真实教师标注、分组留出、章节覆盖和模型摘要复核前，生产应保持两个阈值未设置。更换模型、维度、学校或映射清单后，在独立目录从游标 0 重建并复核。hash 降级不会提供推荐。

应用 lifespan 管理两个独立 asyncio 循环。回执每 15 秒检查一次，Feed 每 60 秒检查一次。投递失败保留 SQLite 记录，非暂时性业务错误隔离。暂停联动保留已展示证据和导航，关闭回执会同时停止 HSP 带题会话生成新提示。校时证据更正仅允许内部重算原事件关联的服务端样本，保留原始上报并写审计。不要手动重建或删除 outbox。

## 前端与浏览器

```bash
cd frontend
npm ci --prefer-offline --no-audit --no-fund
npm test
VITE_PUBLIC_BASE=/studyagent/ npm run build
VITE_PUBLIC_BASE=/studyagent/ ./node_modules/.bin/vite preview --host 127.0.0.1 --port 18171 --strictPort
```

在另一终端从仓根运行 `node frontend/tests/integrationEntry.browser.mjs`。该独立检查使用本地 Chrome 和 Playwright，可用 `PLAYWRIGHT_MODULE` 指向临时安装的 playwright-core 的 index.mjs 文件 URL。脚本只访问回环预览地址，使用合成 API 响应，核对首请求、触控、同窗返回、重复键拒绝和 IndexedDB 原证据补传。实际四仓互通、WebView 83 真机、网关 ACL 与 TLS 仍需联合验收。
