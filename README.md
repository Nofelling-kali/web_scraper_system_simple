# Atlas Collector

**双引擎 · 十三层 · 默认零运行时依赖的 Web 数据采集平台公开 MVP**

Atlas Collector 是一个面向工程面试与代码评审的脱敏作品集项目：它把一套生产采集平台的核心骨架压缩成**可运行、可测试、可压测**的最小版本，重点展示双引擎路由、失败语义、真实 Chromium 页面兜底、并发与背压、数据治理、存储演进和工程约束，而不是提供任何第三方站点的采集或绕过能力。

Demo 只访问 `127.0.0.1` 上的本地 mock 站点，所有数据均为合成数据；仓库不包含真实签名 SDK、TLS 指纹模板、反检测补丁、验证码求解器、真实代理/账号/会话或站点知识库。

`Python 3.10+` · `默认仅标准库（Playwright 为可选 extra）` · `106 个测试` · `MIT`

---

## 1. 这个项目展示什么

| 关注点 | 实现方式 | 可以怎么验证 |
|---|---|---|
| **双引擎** | 签名 HTTP 快路径 + 浏览器兜底路径，共用同一 `Engine` 契约；支持 challenge 与 HTML/Canvas 渲染壳 | `collector/engines/`、Demo 的 `engine=browser` 溯源 |
| **真实 Chromium（可选）** | `PlaywrightChromiumBackend` 在真实 headless Chromium 中执行 JS、Canvas 与 XHR | `tests/test_playwright_browser.py`、`--browser-backend playwright --with-canvas` |
| **十三层职责划分** | 业务适配、编排、身份、引擎、浏览器、挑战、治理、存储、观测等各有边界 | 下方架构表、`docs/architecture.md` |
| **失败语义** | 只在显式浏览器信号（`ChallengeRequired` / `BrowserRequired` / target 标记）时兜底；重试、熔断、显式错误各司其职 | `tests/test_engines.py`、`tests/test_fetch.py` |
| **并发与资源边界** | 有界队列 + 阻塞提交背压、Token Bucket、身份租约池、快路径熔断 | `tests/test_scheduler.py`、`tests/test_identity.py` |
| **数据工程** | raw 原始快照与 clean 派生数据分离、自动去重、`engine` 来源溯源、SQLite 前向迁移 | `tests/test_governance.py`、`tests/test_storage.py` |
| **架构防腐** | `CollectorApp` 唯一组合根；AST 测试检查包依赖只能向下 | `tests/test_architecture.py` |
| **可复现证据** | 零依赖 Demo、106 个测试（103 个零依赖 + 3 个可选真实 Chromium 集成）、本地基准脚本、GitHub Actions CI | 下方命令与 `docs/benchmarking.md` |

---

## 2. 核心设计：双引擎

大多数请求只需要签名 HTTP；浏览器上下文启动慢、内存高，是昂贵资源。因此本项目的原则是：**把浏览器留给真正需要它的流量。**

```mermaid
flowchart TD
    A["ProfileTarget → Task"] --> B["Scheduler 有界队列 + Worker"]
    B --> C["IdentityPool 1:1:1 租约"]
    C --> D{"DualEngineRouter"}
    D -->|"默认先试快路径"| E["HttpEngine → FetchClient"]
    E -->|"403 + challenge_required / challenge"| H["BrowserEngine → BrowserBackend"]
    E -->|"200 + HTML/渲染壳"| H
    D -->|"target 标记 requires_browser 或熔断打开"| H
    E -->|"200 + 合法 JSON"| RES["EngineResult(engine=http)"]
    H -->|"成功"| BRES["EngineResult(engine=browser)"]
    RES --> RAW["save_raw：原始快照 + engine 来源"]
    BRES --> RAW
    RAW --> GOV["GovernancePipeline：解析 / 清洗 / 校验 / 去重"]
    GOV --> CLEAN["save_clean：派生数据"]
    E -->|"401 / 普通 403 / 重试耗尽 / JSON 契约错误"| ERR["显式失败，不兜底"]
```

### 2.1 兜底触发矩阵

| 快路径结果 | 客户端行为 | 是否升级到浏览器 | 设计理由 |
|---|---|---|---|
| `200` + 合法 JSON | 返回 `EngineResult(engine="http")` | 否 | 正常快路径 |
| `403` + `error` 为 `challenge_required` / `challenge` | 抛 `ChallengeRequired` | **是** | 站点明确要求浏览器会话 |
| `200` + HTML 渲染壳（`Content-Type` 为 `text/html` / `application/xhtml+xml`，或未声明 JSON 时响应体以 `<!doctype html>` / `<html` 开头） | 抛 `BrowserRequired` | **是** | 页面需要执行 JS、Canvas/WebGL 或后续 XHR，纯 HTTP 只能拿到壳 |
| target 适配器声明 `requires_browser` | 路由器跳过快路径，`engine.http.bypassed += 1` | **是（直接）** | 业务已知是复杂 WebGUI 页面，省掉必败的一跳 |
| `401` / 验签失败 / 普通 `403` | 抛 `FetchError` | 否 | 签名或身份问题，兜底只会掩盖 Bug |
| `200` + 非法 JSON（`Content-Type` 为 JSON 或非 HTML 内容） | 抛 `EngineError` | 否 | 数据契约问题，应先修解析或接口 |
| `429` / `5xx` / 连接错误 / 超时 | `FetchClient` 尊重 `Retry-After` 并指数退避重试；耗尽后抛 `RetryableFetchError` | 否 | 瞬时故障靠重试解决，浏览器不是重试器 |
| 快路径熔断打开 | 跳过 HTTP，直接走兜底，`engine.http.short_circuit += 1` | 是 | 连续失败后省掉必败的一跳 |

### 2.2 快路径熔断器

`CircuitBreaker` 只保护快路径：连续失败/挑战/`BrowserRequired` 达到阈值（默认 3 次）后打开，冷却期（默认 30 秒）内直接走兜底；冷却到期进入半开状态允许探测，成功则关闭并清零，失败则重新计时。半开状态下并发请求可能同时探测，这是公开 MVP 在文档中明确记录的简化，生产版本可加入 single-flight。

### 2.3 关键取舍

- **为什么不在任何快路径失败时都兜底？** 兜底路径昂贵，而且会把签名错误、解析错误、网络抖动全部掩盖成"浏览器能成功"。把"站点要求浏览器"建模成显式信号：`ChallengeRequired`、`BrowserRequired` 与 target 的 `requires_browser` 标记；路由器只对这些信号放行升级。
- **HTML 壳与坏 JSON 怎么区分？** 明确声明 `text/html` / `application/xhtml+xml`，或在没有声明 JSON 时响应体以 HTML 文档开头，才算渲染壳；`application/json` 标签下的坏数据仍是 `EngineError`，不会触发浏览器。
- **为什么熔断快路径而不是兜底路径？** 连续挑战/HTML 壳说明站点当前阶段就是要浏览器，再试快路径只是浪费一次往返；兜底是最后手段，失败应直接暴露。
- **怎么观测兜底成本？** 每个引擎分别记录请求、成功、挑战、HTML 触发、声明跳过、错误、兜底次数和延迟分位；核心 SLI 是 `engine.fallback.used / tasks.submitted`、`engine.http.challenge` 与 `engine.http.browser_required`。
- **浏览器解决什么、不解决什么？** 浏览器解决 DOM/JS/Canvas/WebGL/XHR 运行时环境；它不会自动把页面变成结构化字段。等待哪个信号、读取哪个结果仍是 `BrowserBackend` / 页面适配器的职责。

### 2.4 真实 Chromium（可选）与 Canvas 场景

默认安装不引入任何第三方包，使用 `SimulatedBrowserBackend` 演示挑战令牌流程；它不执行 JS，也**不会伪造 Canvas 渲染结果**——遇到 `u1007` 会明确失败。需要真实浏览器时安装可选 extra：

```powershell
pip install -e ".[browser]"
python -m playwright install chromium
# 或复用本机已安装的 Chrome / Edge：
# python -m demo.run_demo --browser-backend playwright --browser-channel chrome --with-canvas
```

`PlaywrightChromiumBackend` 的行为：

1. 懒加载 `playwright`，默认安装完全不导入它；
2. 对每次浏览器兜底启动一个**全新 headless Chromium**（单次调用内自包含、线程安全、无泄漏；生产版应改为浏览器上下文池）；
3. 携带与模拟器相同的 mock 浏览器会话头打开签名后的 URL；
4. 若响应是受保护的 JSON，直接返回网络响应体；若是 HTML 页面，等待页面自定义就绪钩子（默认 `window.__ATLAS_READY__ === true`），读取 `window.__ATLAS_RESULT__` 并序列化为 JSON；钩子均可通过构造参数配置；
5. 不包含隐身补丁、指纹伪造、验证码求解或任何站点脚本。

本地 `u1007` Canvas 场景：`/api/profile?user_id=u1007` 在验签通过后返回 `200 text/html` 壳；页面 JS 在 `<canvas>` 上绘制图案、读取像素计算校验和，再带着 `X-Render-Mode: canvas` 与 `X-Canvas-Checksum` 请求 `/webgui/profile`；该端点缺少渲染头会返回 `403 render_required`。页面拿到 profile JSON 后设置 `window.__ATLAS_RESULT__` 与 `window.__ATLAS_READY__`。于是完整链路是：

```text
HttpEngine → 200 text/html → BrowserRequired
  → BrowserEngine(PlaywrightChromiumBackend) → 真实 Chromium 执行 Canvas + XHR
  → EngineResult(engine="browser") → raw(rendered_with="canvas") → Governance → clean
```

---

## 3. 核心设计：十三层架构

十三层是**职责模型**，不是十三个顶层目录。公开版按职责合并进 `collector/` 的包，但依赖方向由测试强制约束。

| # | 层 | 职责 | 公开 MVP 对应 | 状态 |
|---|---|---|---|---|
| 1 | **Business** 业务适配 | 外部标识 → 请求 URL 与任务，隔离站点差异 | `collector/business/profile.py`（`ProfileTarget`，可声明 `browser_required_targets`） | 已实现：单个 mock target |
| 2 | **Orchestration** 编排调度 | 任务生命周期、并发控制、背压、失败隔离 | `collector/orchestration/scheduler.py`（`Scheduler`） | 已实现：有界队列 + worker 池 |
| 3 | **Operations** 运营与身份 | 账号 ↔ 指纹 ↔ 出口 1:1:1 绑定与租约 | `collector/identity/`（`BindingRegistry`、`IdentityPool`） | 已实现：内存实现，无真实代理/账号 |
| 4 | **Engine** 双引擎 | 快路径、兜底路径、路由、熔断、请求管线 | `collector/engines/` + `collector/fetch/` + `collector/signing/` | 已实现：HTTP 快路径 + 模拟/真实浏览器兜底 |
| 5 | **Browser / CDP** 浏览器驱动 | 浏览器生命周期、页面执行、Canvas/JS 渲染 | `BrowserBackend` 协议 + `SimulatedBrowserBackend` + 可选 `PlaywrightChromiumBackend` | 已实现：真实 Chromium 可选后端；浏览器池/CDP 细节不包含 |
| 6 | **CAPTCHA** 挑战求解 | 挑战识别与求解 | mock 站点的 `/browser/session` 挑战流程 | 仅模拟流程；真实求解器不公开 |
| 7 | **Reconnaissance** 侦察探测 | 站点、接口、环境探测 | — | 公开版不包含 |
| 8 | **Knowledge** 站点知识 | 站点模板、选择器、厂商知识库 | — | 公开版不包含 |
| 9 | **Data Governance** 数据治理 | 解析 → 清洗 → 校验 → 去重；raw/clean 分离 | `collector/governance/pipeline.py` | 已实现 |
| 10 | **Storage** 存储 | raw 不可变、clean 可派生、来源溯源 | `collector/storage/`（`SqliteStore`、`JsonlStore`） | 已实现：SQLite WAL + 前向迁移 |
| 11 | **Observability & Log** 可观测与日志 | 指标、延迟分位、结构化日志 | `collector/observability/metrics.py`、`collector/core/logging.py` | 已实现：进程内指标 + JSON 日志 |
| 12 | **Tools** 工具 | 配置、错误、模型、URL 规范化等公共设施 | `collector/core/` | 已实现：标准库 |
| 13 | **Self-check / QA** 自检与质量 | 单测、集成、E2E、架构守护、CI、压测 | `tests/`、`benchmarks/`、`.github/workflows/ci.yml` | 已实现：106 个测试（3 个可选真实 Chromium）+ 基准 + CI |

### 3.1 包结构与依赖方向

```text
collector/
├─ core/            rank 0   配置、错误、领域模型、URL 规范化、日志
├─ observability/   rank 0   计数器、仪表、延迟分位
├─ signing/         rank 1   Signer 协议 + MockSigner（本地 HMAC-SHA256）
├─ identity/        rank 1   1:1:1 绑定注册表 + 身份租约池
├─ governance/      rank 1   解析 → 清洗 → 校验 → 去重
├─ storage/         rank 1   Storage 协议 + SQLite WAL / JSONL 适配器
├─ business/        rank 1   ProfileTarget：URL、任务与浏览器需求标记
├─ fetch/           rank 2   FetchClient、TokenBucket、重试、Transport
├─ engines/         rank 3   HttpEngine、BrowserEngine、Router、Breaker、Playwright 后端
├─ orchestration/   rank 4   Scheduler：有界队列 + worker 池 + 背压
└─ app.py           rank 5   CollectorApp：唯一组合根 / 应用服务
demo/               rank 6   本地 mock 站点与 CLI
benchmarks/         rank 6   基准脚本
```

**规则：模块只能导入 rank 不大于自己的模块。** `tests/test_architecture.py` 用 `ast` 解析 `collector/`、`demo/`、`benchmarks/` 下的全部导入（含相对导入），任何向上依赖或未归层的模块都会让测试失败。`CollectorApp` 是唯一装配点，`demo/run_demo.py` 只负责启动 mock 站点、提交用户列表和打印结果。

---

## 4. 快速开始

要求 Python 3.10+，**默认没有第三方依赖**，克隆后直接运行：

```powershell
# 1. 端到端 Demo（只访问 127.0.0.1；默认 7 个任务，使用模拟浏览器）
python -m demo.run_demo

# 2. 全部测试（共 106 个；未安装 Playwright/浏览器时 3 个真实 Chromium 用例按测试类整体跳过）
python -m unittest discover -s tests -t .

# 3. 本地基准（约 10–20 秒）
python -m benchmarks.bench --requests 500
```

未安装 Playwright 或可启动浏览器时，`unittest` 汇总为 `Ran 103 tests ... OK (skipped=1)`：3 个真实 Chromium 用例同属一个测试类，按类整体跳过（计 1 条 skip 记录）。本机安装 Playwright + 系统 Chrome 时实测 `Ran 106 tests ... OK`（约 16 秒）。

可选安装为命令：

```powershell
pip install -e .
atlas-demo
atlas-bench --requests 500
```

可选安装真实 Chromium 后端并运行 Canvas 场景（只访问 `127.0.0.1`）：

```powershell
pip install -e ".[browser]"
python -m playwright install chromium

# 默认模拟后端 + Canvas 用户：u1007 会明确失败，证明模拟器不伪造渲染结果
python -m demo.run_demo --with-canvas

# 真实 Chromium 跑 8 个任务（含 u1007 Canvas 页面）
python -m demo.run_demo --browser-backend playwright --with-canvas --db data/canvas-demo.db

# 如果本机已有 Chrome/Edge，可复用而无需下载 Playwright Chromium
python -m demo.run_demo --browser-backend playwright --browser-channel chrome --with-canvas --db data/canvas-demo.db
```

配置通过环境变量读取，变量清单见 [`.env.example`](.env.example)（项目本身不自动加载 `.env` 文件）；`run_demo.py` 的 CLI 参数会覆盖对应配置。运行时产物默认写入 `data/`，已加入 `.gitignore`。

### 4.1 Demo 场景

| 用户 | mock 站点行为 | 客户端路径 | 结果 |
|---|---|---|---|
| `u1001` / `u1003` / `u1005` | 正常返回 profile | `HttpEngine` | succeeded，`engine=http` |
| `u1002` | 前两次返回 `503` + `Retry-After: 0`，第三次成功 | `HttpEngine` → `FetchClient` 内部重试 2 次 | succeeded；`attempts=1`，`fetch.retries=2` |
| `u1004` / `u1006` | 快路径返回 `403 challenge_required`；需浏览器会话令牌 | `HttpEngine` → `ChallengeRequired` → `BrowserEngine` | succeeded，`engine=browser` |
| `u_bad` | 返回 `200`，但 `followers` 非整数、缺少昵称 | `HttpEngine` 成功；治理抛 `ValidationError` | failed；raw 仍保留，clean 不写入 |
| `u1007`（`--with-canvas`） | `/api/profile` 返回 `200 text/html` Canvas 壳；页面 JS 绘制 Canvas、计算像素校验和，再带渲染头请求 `/webgui/profile` | `HttpEngine` → `BrowserRequired` → `BrowserEngine` | 模拟后端：failed（`EngineUnavailable`，不伪造）；Playwright 后端：succeeded，`engine=browser`，raw 含 `rendered_with=canvas` |

`u1002` 的 `attempts=1` 与 `fetch.retries=2` 是**分层重试**的直接体现：瞬时 HTTP 故障在 `FetchClient` 内消化，不消耗任务级重试，也不升级到浏览器。

### 4.2 默认 Demo 真实运行输出（节选）

```text
=== tasks ===
task-1   u1001    succeeded  engine=http     attempts=1
task-2   u1002    succeeded  engine=http     attempts=1
task-3   u1003    succeeded  engine=http     attempts=1
task-4   u1004    succeeded  engine=browser  attempts=1
task-5   u1005    succeeded  engine=http     attempts=1
task-6   u1006    succeeded  engine=browser  attempts=1
task-7   u_bad    failed     engine=http     attempts=1  error=ValidationError: followers must be an integer, got 'not-a-number'

=== storage ===
raw=7  clean=6

=== engines ===
http:    attempts=7 success=5 challenges=2 browser_required=0 bypassed=0 errors=0 short_circuit=0
browser: fallbacks=2 success=2 errors=0

=== metrics ===
counters:
  engine.browser.requests = 2
  engine.browser.success = 2
  engine.fallback.used = 2
  engine.http.challenge = 2
  engine.http.requests = 7
  engine.http.success = 5
  fetch.requests = 9
  fetch.retries = 2
  fetch.retryable = 2
  governance.invalid = 1
  governance.valid = 6
  tasks.failed = 1
  tasks.started = 7
  tasks.submitted = 7
  tasks.succeeded = 6
```

要点：**7 个任务，6 个成功，1 个失败；raw=7，clean=6**。`u_bad` 在治理阶段失败，但原始响应仍然落库且保留了 `engine=http` 来源；`u1004` / `u1006` 的 raw 记录来源为 `engine=browser`。完整输出还包括存储样本、各阶段延迟分位与队列深度；加 `--json` 可得到机器可读摘要。

### 4.3 真实 Chromium Canvas 运行输出（节选）

以下为本机运行 `python -m demo.run_demo --browser-backend playwright --browser-channel chrome --with-canvas --log-level CRITICAL` 的实测输出节选（单次运行，仅访问 `127.0.0.1`）：

```text
=== tasks ===
task-1   u1001    succeeded  engine=http     attempts=1
task-2   u1002    succeeded  engine=http     attempts=1
task-3   u1003    succeeded  engine=http     attempts=1
task-4   u1004    succeeded  engine=browser  attempts=1
task-5   u1005    succeeded  engine=http     attempts=1
task-6   u1006    succeeded  engine=browser  attempts=1
task-7   u_bad    failed     engine=http     attempts=1  error=ValidationError: followers must be an integer, got 'not-a-number'
task-8   u1007    succeeded  engine=browser  attempts=1

=== storage ===
raw=8  clean=7

=== engines ===
http:    attempts=8 success=5 challenges=2 browser_required=1 bypassed=0 errors=0 short_circuit=0
browser: fallbacks=3 success=3 errors=0
```

关键计数：`engine.http.browser_required = 1`、`engine.http.challenge = 2`、`engine.fallback.used = 3`、`engine.browser.success = 3`、`fetch.requests = 10`、`fetch.retries = 2`。`u1007` 的 raw 记录为 `engine=browser`，payload 含 `"rendered_with": "canvas"`，clean 记录为 Grace / 2048 followers。

这次单次运行里 `engine.browser.latency` 为 count=3、p50≈2.10s、p95≈2.10s、max≈2.69s：因为每个浏览器兜底都会启动一个全新的 headless Chromium。它只用于说明真实浏览器的成本量级，**不是**正式基准，也受机器负载、Chrome 版本和并发影响；生产版本应使用浏览器/上下文池。

---

## 5. 工程化能力地图

| 能力 | 落点 | 关键设计 | 证据 |
|---|---|---|---|
| **双引擎路由** | `collector/engines/router.py` | 只对 `ChallengeRequired` / `BrowserRequired` / target `requires_browser` 兜底；按引擎与触发原因记录指标 | `tests/test_engines.py`、`tests/test_e2e.py` |
| **真实 Chromium 兜底** | `collector/engines/playwright_browser.py` | 可选 extra；懒加载；每次兜底独立 headless Chromium；页面就绪/结果钩子可配置；无隐身补丁 | `tests/test_playwright_browser.py` |
| **熔断与恢复** | `collector/engines/breaker.py` | closed → open → half-open；失败探测重新计时；挑战与 HTML 触发都计入快路径失败 | `tests/test_engines.py` |
| **请求管线** | `collector/fetch/` | 签名 → 令牌桶 → Transport → 重试；`allow_statuses` 显式契约；`Retry-After` + 指数退避 + 抖动 | `tests/test_fetch.py` |
| **1:1:1 身份一致性** | `collector/identity/` | 账号、指纹、非空代理各自唯一；租约在 `finally` 归还；签名绑定 identity | `tests/test_identity.py` |
| **并发与背压** | `collector/orchestration/scheduler.py` | 有界队列；队列满阻塞提交；任务边界隔离异常；`task_done` 在 `finally` | `tests/test_scheduler.py` |
| **数据治理** | `collector/governance/pipeline.py` | 解析、清洗、校验、去重；raw 先落库，坏数据不污染 clean | `tests/test_governance.py` |
| **存储与演进** | `collector/storage/` | SQLite WAL + 写锁；`PRAGMA table_info` + `ALTER TABLE` 前向迁移 `engine` 列；JSONL 可替换实现 | `tests/test_storage.py` |
| **可观测性** | `collector/observability/metrics.py` | 计数器、仪表、延迟分位；结构化/JSON 日志可切换；区分 challenge / browser_required / bypassed | `tests/test_core.py`、Demo 输出 |
| **组合根与架构防腐** | `collector/app.py`、`tests/test_architecture.py` | 只有组合根知道如何装配；AST 检查导入方向 | `tests/test_app.py`、`tests/test_architecture.py` |
| **交付质量** | `pyproject.toml`、`.github/workflows/ci.yml` | 默认零运行时依赖；可选 `[browser]` extra；Python 3.10–3.12 矩阵；CI 跑单测与 Demo 冒烟 | 工作流文件 |

几个容易被追问的工程细节：

- **raw 为什么在治理之前写？** 解析规则会变，原始快照必须可回放；即使治理拒绝，也要能看到"哪个引擎、拿到了什么、为什么失败"。
- **旧数据库怎么办？** `SqliteStore` 打开时检查 `raw` 表结构，缺少 `engine` 列就原地 `ALTER TABLE` 并默认填 `unknown`，不丢历史数据。
- **身份会不会串？** 任务开始时从 `IdentityPool` 租一个 `Identity`，整个任务（快路径 + 兜底路径）复用同一个身份，结束时必归还；`MockSigner` 把 `identity_id` 纳入签名，mock 站点会校验。
- **队列会不会把内存打爆？** `Scheduler` 使用 `queue.Queue(maxsize=queue_size)`，生产者提交过快时会被阻塞（默认 5 秒超时抛 `queue.Full`），把压力显式传回上游。
- **真实浏览器会不会拖垮进程？** MVP 每次兜底独立启动并关闭 Chromium，保证线程安全和无残留；代价是启动成本高，所以它必须是可选依赖、只服务显式浏览器流量，生产版再换上下文池。

---

## 6. 本地基准

> 以下数字全部来自**本仓库、本机回环（127.0.0.1）**，用于比较仓库内部的设计选择，**不代表生产站点或真实 Chromium 的性能**。真实 Chromium 未纳入此基准，`dual` 行使用模拟启动成本。

环境：Windows 开发机、Python 3.11.5、客户端与 mock 服务端同进程不同线程、每行 500 请求。下表是**代表性单次运行**；同机重跑时并发 1 的绝对值会受主机瞬时延迟影响（见下方第 5 点）。

```text
== microbenchmarks ==
canonical_url              200000 ops in 1.899s -> 105,325 ops/s
mock_signature             100000 ops in 1.275s -> 78,452 ops/s

== end-to-end (local mock) ==
mode         conc     req/s   p50 ms   p95 ms   max ms fallbacks errors
pooled          1     328.1     0.96    15.99    28.37         0      0
pooled          4    1282.6     2.96     3.93    19.37         0      0
pooled          8    1253.8     6.21     7.31    19.08         0      0
cold            1     148.7     1.45    21.90    25.96         0      0
cold            4     827.6     4.44     5.78    21.58         0      0
cold            8     801.1     9.28    11.28    23.71         0      0
dual(1/4)       1      35.2    15.08    96.41   113.12       125      0
dual(1/4)       4     193.7     2.00    77.37   110.85       125      0
dual(1/4)       8     395.6     3.46    74.37   102.28       125      0
```

怎么读这些数字：

1. **签名不是瓶颈。** `canonical_url` 约 10.5 万次/秒、`mock_signature` 约 7.8 万次/秒，远快于一次 HTTP 往返；所以快路径把签名放在进程内是合理的。真实生产签名器可能更贵，由 `Signer` 契约单独替换和压测。
2. **池化收益取决于初始化成本。** 纯标准库下，`pooled` 相比每个请求新建客户端在并发 1 时约 2.2×（328.1 vs 148.7 req/s），并发 4/8 约 1.55×/1.56×。`cold` 行演示的是测量方法；并发 1 的倍率对主机噪声敏感，重复测量会变化，但 `pooled` 不低于 `cold` 的方向一致。当适配器变成 JS 环境或浏览器上下文时，初始化成本会放大数量级差异。
3. **兜底率与启动成本是双引擎的成本驱动器。** `dual(1/4)` 每 4 个请求有 1 个打受保护用户，即 500 请求触发 125 次兜底；每次兜底模拟 50ms 启动。并发 1 时只有 35.2 req/s、p95 96.41ms；并发 8 提升到 395.6 req/s，但 p95 仍有 74.37ms。这直接支撑了"只在显式浏览器信号兜底 + 快路径熔断 + 监控兜底率"的设计。
4. **模拟值不是 Chromium 实测。** 50ms 是 `SimulatedBrowserBackend(startup_delay=0.05)` 人为设定的成本，不代表真实浏览器启动、内存或稳定性。真实 Chromium 的 Canvas demo 单次运行中每次兜底约 2s（见 §4.3），只作成本量级参考，不是基准表数据。
5. **回环、单进程与主机噪声。** 客户端与 mock 服务端争抢同一个 GIL；`urllib` 每个请求新建连接；单次运行会受主机调度、后台进程和安全扫描影响——我们在同一台机器上观察到并发 1 的 p50 在约 1ms 与约 15ms 之间跳变，吞吐可相差数倍，并发 4/8 与 dual 的相对趋势更稳定。要写进简历或面试材料，应多跑几次取中位数并保留原始输出。

一个真实的压测插曲：最初 300 请求测试时并发 8 反而从约 1240 掉到 573 req/s、`max` 出现约 513ms 毛刺。排查发现是标准库 `ThreadingHTTPServer` 默认 `request_queue_size = 5`（监听 backlog 太小），并发 8 时连接溢出触发 SYN 重传；把 `MockHTTPServer.request_queue_size` 调到 128（并给 handler 开启 `TCP_NODELAY`，避免 headers/body 两次小写入触发 Nagle/延迟 ACK 伪影）后，并发 8 恢复到约 1200–1250 req/s、`max` 降到 20ms 左右。**看到反常数据时，先怀疑测量工具和测试环境，再改业务代码。**

方法、参数、限制和完整解读见 [`docs/benchmarking.md`](docs/benchmarking.md)。

---

## 7. 目录结构

```text
.
├─ collector/                 # 可复用的采集平台核心（默认仅标准库）
│  ├─ app.py                  # CollectorApp：组合根 / 应用服务
│  ├─ business/               # ProfileTarget：URL、任务与浏览器需求标记
│  ├─ core/                   # 配置、错误、模型、URL 规范化、日志
│  ├─ engines/                # HttpEngine、BrowserEngine、Router、Breaker、Playwright 后端
│  ├─ fetch/                  # FetchClient、TokenBucket、重试、Transport
│  ├─ governance/             # 解析、清洗、校验、去重
│  ├─ identity/               # 1:1:1 绑定与租约池
│  ├─ observability/          # 指标与延迟分位
│  ├─ orchestration/          # 有界队列调度器
│  ├─ signing/                # Signer 协议 + MockSigner
│  └─ storage/                # Storage 协议 + SQLite / JSONL
├─ demo/
│  ├─ mock_server.py          # 127.0.0.1 mock 站点（正常/重试/挑战/Canvas WebGUI/坏数据）
│  └─ run_demo.py             # 端到端 CLI
├─ benchmarks/bench.py        # 微基准 + pooled/cold/dual 回环基准
├─ tests/                     # 106 个 unittest（103 零依赖 + 3 可选真实 Chromium 集成）
├─ docs/
│  ├─ architecture.md         # 双引擎 · 十三层：时序、错误模型、指标、扩展点
│  ├─ design-decisions.md     # 10 条 ADR：为什么这样取舍
│  ├─ benchmarking.md         # 基准方法、原始输出、有效性与局限
│  ├─ security-and-ethics.md  # 脱敏边界、安全检查清单、负责任使用
│  └─ interview-notes.md      # 面试提纲与 STAR 故事
├─ .github/workflows/ci.yml   # Python 3.10–3.12 单测 + Demo 冒烟
├─ .env.example               # 环境变量清单
├─ pyproject.toml             # 零依赖打包 + 可选 [browser] extra + 命令入口
├─ SECURITY.md
└─ LICENSE
```

---

## 8. 扩展点：从 MVP 走向生产

每层都通过小契约隔离实现细节；替换适配器不需要修改路由器、治理管线或调度器。

| 契约 | 位置 | 公开实现 | 生产替换 | 影响范围 |
|---|---|---|---|---|
| `Signer` | `collector/signing/base.py` | `MockSigner`（HMAC-SHA256 + 时间戳窗口） | 私有签名适配器 | 仅请求管线入参 |
| `Transport` | `collector/fetch/transport.py` | `UrllibTransport`（忽略环境代理） | 连接池化 HTTP 客户端 / 自定义 TLS 栈 | 仅 `FetchClient` |
| `BrowserBackend` | `collector/engines/browser.py`、`playwright_browser.py` | `SimulatedBrowserBackend`、可选 `PlaywrightChromiumBackend` | 浏览器上下文池 / 站点页面适配器（自定义 ready/result 钩子） | 仅 `BrowserEngine` |
| `Storage` | `collector/storage/base.py` | `SqliteStore`、`JsonlStore` | PostgreSQL / 对象存储 + 仓库 | `CollectorApp` 与存储适配器 |
| 目标适配 | `collector/business/profile.py` | `ProfileTarget`（可选 `browser_required_targets`） | 每站点一个 target adapter | 任务的 URL 构造与浏览器标记 |
| 指标导出 | `collector/observability/metrics.py` | 进程内快照 + 文本报告 | Prometheus / OpenTelemetry exporter | `Metrics` 接口 |
| 编排 | `collector/orchestration/scheduler.py` | 线程池 + 有界队列 | 分布式队列 / 任务图调度 | `CollectorApp` 提交接口 |
| 熔断策略 | `collector/engines/breaker.py` | 阈值 + 冷却 + 半开探测 | 自适应策略 / 单飞探测 | `DualEngineRouter` 构造参数 |

---

## 9. 公开边界：包含什么，不包含什么

**包含**：可运行的本地端到端链路、双引擎路由与降级、`ChallengeRequired` / `BrowserRequired` / target 标记、可选 Playwright 真实 Chromium 后端与本地 Canvas 场景、错误分类、重试与熔断、身份绑定/租约、有界队列背压、数据治理、raw/clean 存储与迁移、分引擎指标、106 个测试、架构导入守护、基准脚本、CI 与设计文档。

**明确不包含**：

- 生产签名 SDK、WASM、浏览器端签名脚本或任何真实站点的签名算法；
- TLS / JA3 / JA4 指纹模板、自定义 TLS 栈、反检测补丁、隐身脚本、指纹伪造、真实浏览器 Profile；
- 验证码识别模型、视觉求解器、打码平台接入；
- 站点知识库、选择器、侦察报告、逆向记录或厂商绕过步骤；
- 真实代理 IP、隧道、跳板机、内网主机、账号、Cookie、Token、会话；
- 真实站点数据、抓包、日志、浏览器二进制或模型权重（Playwright Chromium 由使用者自行安装，不进入仓库）。

**一句话边界：公开"我做了什么工程"，不公开"具体怎么绕过某个站点"。** 详细检查清单与合规提醒见 [`docs/security-and-ethics.md`](docs/security-and-ethics.md)。

---

## 10. 文档

- [架构说明：双引擎 · 十三层](docs/architecture.md) —— 分层职责、端到端时序、兜底矩阵、真实 Chromium 后端、错误模型、线程安全、指标字典、扩展点
- [设计决策记录（ADR）](docs/design-decisions.md) —— 为什么只在显式浏览器信号兜底、为什么可选真实 Chromium、为什么有界队列、raw/clean 分离、默认零依赖等 10 个取舍
- [基准测试说明](docs/benchmarking.md) —— 方法、原始输出、结果解读、有效性与局限
- [安全、脱敏与合规边界](docs/security-and-ethics.md) —— 公开/私有分离、安全检查清单、负责任使用
- [面试速查笔记](docs/interview-notes.md) —— 30 秒/2 分钟介绍、演示顺序、可深讲的 STAR 故事、高频追问

---

## 11. 负责任使用

本仓库仅用于工程能力展示与学习，只访问 `127.0.0.1` 上的本地 mock 服务。如果你基于本仓库扩展真实适配器，请自行确保遵守目标站点的服务条款、`robots.txt` 与适用法律法规，只采集你有权访问的数据，不绕过登录、付费墙或访问控制，并对个人信息执行最小化采集、访问控制、保留期限与审计。

漏洞报告方式见 [`SECURITY.md`](SECURITY.md)。

## License

[MIT](LICENSE) © 2026 Atlas Collector Contributors
