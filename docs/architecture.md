# 架构说明：双引擎 · 十三层

本文描述公开 MVP 的参考架构、各层职责、运行时序、失败语义和扩展点。
一句话概括：**用最小的可运行代码，把生产采集平台的骨架完整立起来；敏感能力只保留接口，默认零依赖，浏览器兜底可选接入真实 Chromium。**

---

## 1. 设计目标

1. **双引擎**：快路径（签名 HTTP）优先，只有显式浏览器信号（challenge、HTML 渲染壳、target 标记）才升级到兜底路径。
2. **十三层**：沿用完整平台的职责划分，每层有清晰边界；公开版按职责合并为 `collector/` 下的包，不复制十三个顶层目录。
3. **工程化可验证**：类型化错误、有界队列、背压、身份一致性、数据治理、raw/clean 分离、来源溯源、指标、测试、基准、CI、架构导入方向检查。
4. **可脱敏发布**：生产签名 SDK、TLS 指纹、反检测、验证码、站点知识库、真实代理与账号全部不进入公开仓，改成接口、模拟器、普通 headless Chromium 适配器或明确标注"未包含"。

非目标：公开版不是开箱即用的第三方站点采集工具，也不提供任何绕过第三方风控的能力。Demo 只访问 `127.0.0.1` 上的本地 mock 站点。

---

## 2. 参考架构：十三层

状态图例：● 公开 MVP 已实现　◐ 接口 + 本地模拟 / 可选基础实现　○ 生产私有，不随公开仓发布

| # | 层 | 职责 | 公开 MVP 对应 | 状态 |
|---|---|---|---|---|
| 1 | **Business** 业务适配 | 把外部标识转成请求 URL 与任务，可声明浏览器需求，隔离站点差异 | `collector/business/profile.py`（`ProfileTarget`） | ● 单 mock target + `browser_required_targets` 标记 |
| 2 | **Orchestration** 编排调度 | 任务生命周期、并发控制、背压、失败隔离 | `collector/orchestration/scheduler.py`（`Scheduler`） | ● 有界队列 + 线程池；生产层的任务图/Brain 未包含 |
| 3 | **Operations** 运营与身份 | 账号 ↔ 指纹 ↔ 出口的 1:1:1 绑定与租约 | `collector/identity/`（`BindingRegistry`、`IdentityPool`） | ● 内存实现；无真实账号/代理 |
| 4 | **Engine** 双引擎 | 快路径 + 兜底路径、路由、熔断、请求管线 | `collector/engines/` + `collector/fetch/` + `collector/signing/` | ● HTTP 快路径 + 模拟/真实浏览器兜底 |
| 5 | **Browser / CDP** 浏览器驱动 | 浏览器生命周期、页面执行、Canvas/JS 渲染 | `BrowserBackend` + `SimulatedBrowserBackend` + 可选 `PlaywrightChromiumBackend` | ◐ 普通 headless Chromium 可选；CDP 细节、隐身、浏览器池不公开 |
| 6 | **CAPTCHA** 挑战求解 | 验证码 / 挑战的识别与求解 | Demo mock 站点的 `/browser/session` 挑战流程 | ◐ 仅模拟流程；真实求解器不公开 |
| 7 | **Reconnaissance** 侦察探测 | 站点、接口、环境探测 | 未包含；快路径的 challenge/HTML 识别只覆盖运行时 | ○ 生产私有 |
| 8 | **Knowledge** 站点知识 | 站点模板、选择器、厂商知识库 | 未包含 | ○ 生产私有 |
| 9 | **Data Governance** 数据治理 | 解析 → 清洗 → 校验 → 去重；raw/clean 分离 | `collector/governance/pipeline.py`（`GovernancePipeline`） | ● 单 profile 契约 |
| 10 | **Storage** 存储 | raw 不可变、clean 可派生、来源溯源 | `collector/storage/`（`SqliteStore`、`JsonlStore`） | ● SQLite WAL + 前向迁移；JSONL |
| 11 | **Observability & Log** 可观测与日志 | 指标、延迟分位、结构化日志 | `collector/observability/metrics.py`、`collector/core/logging.py` | ● 进程内指标注册表 + JSON 日志 |
| 12 | **Tools** 工具 | 配置、错误、模型、URL 规范化等公共设施 | `collector/core/`（`Settings`、错误、`canonical_url` 等） | ● 标准库实现 |
| 13 | **Self-check / QA** 自检与质量 | 单测 / 集成 / 端到端、架构守护、CI、压测 | `tests/`、`benchmarks/`、`.github/workflows/ci.yml` | ● 106 个测试（103 零依赖 + 3 可选真实 Chromium）+ 压测脚本 + CI 矩阵 |

> 十三层是职责划分，不是十三个 Python 包。公开版把低层公共设施合并进 `core`，把引擎相关合并进 `engines` / `fetch` / `signing`，但层与层之间的依赖方向由 `tests/test_architecture.py` 强制检查。

---

## 3. 包结构与依赖方向

```text
collector/
├─ core/            rank 0   配置、错误、领域模型、URL 规范化、日志（observability 同为 rank 0）
├─ observability/   rank 0   进程内指标：计数器、仪表、延迟分位
├─ signing/         rank 1   Signer 协议 + MockSigner（HMAC-SHA256 over canonical URL）
├─ identity/        rank 1   1:1:1 绑定注册表 + 身份租约池
├─ governance/      rank 1   解析 → 清洗 → 校验 → 去重
├─ storage/         rank 1   Storage 协议 + SQLite WAL / JSONL 适配器
├─ business/        rank 1   ProfileTarget：URL、任务与浏览器需求标记
├─ fetch/           rank 2   FetchClient、TokenBucket、重试、Transport
├─ engines/         rank 3   HttpEngine、BrowserEngine、DualEngineRouter、CircuitBreaker、PlaywrightChromiumBackend
├─ orchestration/   rank 4   Scheduler：有界队列 + worker 池 + 背压
└─ app.py           rank 5   CollectorApp：组合根 / 应用服务
demo/               rank 6   本地 mock 站点与 CLI（只做表现层）
benchmarks/         rank 6   基准脚本（通过公开接口组装）
```

**规则：模块只能导入 rank 不大于自己的模块。** `tests/test_architecture.py` 用 `ast` 解析 `collector/`、`demo/`、`benchmarks/` 下的全部导入（包括相对导入），发现向上依赖或未归层模块即失败。

`CollectorApp` 是唯一的组合根：只有它知道如何把业务目标、调度器、身份池、双引擎路由器、治理管线和存储装配在一起。`demo/run_demo.py` 只负责启动 mock 站点、构造 `CollectorApp`、提交用户列表和打印结果。`browser_backend` 参数选择 `SimulatedBrowserBackend`（默认）或 `PlaywrightChromiumBackend`（可选）；Playwright 仅在真正执行浏览器兜底时懒加载。

---

## 4. 端到端时序

```mermaid
sequenceDiagram
    actor CLI as demo.run_demo
    participant App as CollectorApp
    participant Q as Scheduler
    participant P as IdentityPool
    participant R as DualEngineRouter
    participant H as HttpEngine / FetchClient
    participant B as BrowserEngine
    participant G as GovernancePipeline
    participant S as Storage
    participant M as Metrics

    CLI->>App: run(user_ids)
    App->>Q: submit(task)（队列满则阻塞）
    Q->>P: lease()
    P-->>Q: Identity
    Q->>R: fetch(url, identity, requires_browser)
    alt target 标记 requires_browser
        R->>B: 直接兜底（bypassed）
    else 默认
        R->>H: 先走快路径
        H-->>R: 403 challenge_required → ChallengeRequired
        R->>B: 兜底
        Note over H,B: 或 200 text/html → BrowserRequired → 兜底
    end
    B-->>R: EngineResult(engine="browser")
    R-->>Q: EngineResult
    Q->>S: save_raw（带 engine 来源）
    Q->>G: process(payload)
    G-->>Q: clean record 或 ValidationError
    Q->>S: save_clean
    Q-->>Q: queue.task_done()
    App->>Q: drain()
    CLI->>App: summary(tasks)
    Note over M: 各层在调用点累加指标，summary 读取快照
```

对应代码路径：

1. `demo/run_demo.py` 在 `127.0.0.1` 启动 mock 站点，打开 `SqliteStore`，构造 `CollectorApp`。
2. `CollectorApp.__init__` 注册身份（1:1:1 冲突即抛 `BindingConflict`），创建身份池、`MockSigner`、`FetchClient`、`HttpEngine`、`BrowserEngine(backend)`、`DualEngineRouter`、`GovernancePipeline`、`Scheduler` 并启动 worker。
3. `app.run(users)` 通过 `ProfileTarget.task` 生成任务（含 `requires_browser` 标记），提交到有界队列；队列满时 `submit` 阻塞，把压力传回生产者。
4. worker 从 `IdentityPool.lease()` 取得一个身份（task 结束必归还）。
5. `DualEngineRouter.fetch` 先检查 target 标记；否则尝试 `HttpEngine`，`FetchClient` 完成签名 → 令牌桶 → Transport → 重试。
6. 快路径收到 `403` 且响应体 `error` 为 `challenge_required` / `challenge` 时抛 `ChallengeRequired`；收到 `200` HTML 渲染壳时抛 `BrowserRequired`；两者都升级到 `BrowserEngine`。
7. 兜底后端执行"浏览器会话引导 → 带浏览器头的签名请求"；默认 `SimulatedBrowserBackend` 用纯 HTTP 模拟令牌流程；可选 `PlaywrightChromiumBackend` 启动真实 headless Chromium、执行页面 JS/Canvas/XHR。
8. `EngineResult` 携带 `engine` 来源返回。
9. `CollectorApp._handle` **先写 raw**（即使治理失败也保留原始数据与来源），再走治理；合法记录写入 clean，重复记录跳过，非法记录抛 `ValidationError` 使任务失败。
10. `app.summary(tasks)` 汇总任务状态、存储计数与指标快照；`app.close()` 排空队列、停止 worker、关闭存储。

---

## 5. 双引擎策略

### 5.1 快路径（HttpEngine）

- 复用 `FetchClient`：签名、限流、传输、重试都在这一层完成。
- `FetchClient.get(..., allow_statuses=(403,))` 让 `HttpEngine` 能检查 403 响应体；其余 4xx 仍直接抛 `FetchError`。
- `200` 且 JSON 合法：返回 `EngineResult(engine="http")`。
- `200` 且是 HTML 渲染壳：抛 `BrowserRequired`，交给路由器。
  - `Content-Type` 包含 `text/html` 或 `application/xhtml+xml`；或
  - 没有声明 JSON 时，响应体去掉前导空白后以 `<!doctype html` / `<html` 开头。
- `200` 但 JSON 非法：抛 `EngineError`，**不兜底**；即使 `Content-Type: application/json` 下响应体是 HTML，也按 JSON 契约错误处理。
- `403 + challenge`：抛 `ChallengeRequired`，交给路由器。
- `401`、普通 `403`、其他 4xx：`FetchError`，**不兜底**。
- `429` / `5xx` / 连接错误 / 超时：`FetchClient` 指数退避重试；重试耗尽抛 `RetryableFetchError`，**不兜底**。

### 5.2 兜底路径（BrowserEngine）

- 依赖 `BrowserBackend` 协议：`fetch_json(url, identity) -> Response`。
- 公开实现一：`SimulatedBrowserBackend`（默认，零依赖，明确标注为模拟器）：
  - 可配置 `startup_delay`（默认 50ms）模拟浏览器/上下文启动成本，**不是 Chromium 实测值**；
  - 访问 `/browser/session` 获取 challenge 与 nonce，按 mock 约定计算一次性 token；
  - 带 `X-Engine: browser` 与 `X-Browser-Token` 发出签名请求；
  - 不执行 JS、不渲染 Canvas；遇到 `u1007` 的 HTML 壳会在 JSON 解析处明确失败（`EngineUnavailable`），不会伪造成功。
- 公开实现二：`PlaywrightChromiumBackend`（可选 `[browser]` extra，`collector/engines/playwright_browser.py`）：
  - `playwright` 懒加载，默认安装不导入；
  - 启动全新 headless Chromium（每次调用独立实例，线程安全且无泄漏；不是池化）；
  - 上下文附带与模拟器相同的 `X-Engine` / `X-Browser-Token` 请求头打开签名 URL；
  - JSON 响应直接返回网络响应体；HTML 响应等待页面就绪钩子（默认 `window.__ATLAS_READY__ === true`），读取结果钩子（默认 `window.__ATLAS_RESULT__`）并序列化为 JSON；两者可通过构造参数覆盖；
  - 不含任何隐身、指纹伪造、验证码求解或厂商脚本。
- 真实部署：实现同一协议即可替换为浏览器上下文池 / 专用浏览器 worker / 站点页面适配器，路由器、指标、熔断器不需要改。

### 5.3 兜底触发矩阵

| 情况 | 路由/快路径行为 | 是否兜底 | 原因 |
|---|---|---|---|
| 200 + 合法 JSON | 返回 `EngineResult(engine="http")` | 否 | — |
| 403 + `challenge_required` / `challenge` | `ChallengeRequired` | **是** | 站点明确要求浏览器上下文 |
| 200 + HTML 渲染壳 | `BrowserRequired` | **是** | DOM/JS/Canvas/WebGL/XHR 需要页面运行时 |
| target 适配器声明 `requires_browser` | 跳过快路径，`engine.http.bypassed += 1` | **是（直接）** | 已知复杂 WebGUI 页面，省掉必败一跳 |
| 401 / 验签失败 / 普通 403 | `FetchError` | 否 | 签名或身份 Bug，兜底会掩盖问题并浪费浏览器容量 |
| 200 + 非法 JSON（JSON 契约路径） | `EngineError` | 否 | 数据契约问题，应先修解析 |
| 429 / 5xx / 网络错误 | 重试（`Retry-After` + 指数退避 + 抖动） | 重试耗尽也不兜底 | 瞬时故障靠重试解决，浏览器不是重试器 |
| 快路径熔断打开 | 跳过，`engine.http.short_circuit += 1` | 是（直接兜底） | 连续失败后省掉必败的一跳 |

### 5.4 快路径熔断器

`collector/engines/breaker.py`：

- **closed**：正常尝试快路径；成功清零连续失败计数。
- **open**：连续失败/挑战/`BrowserRequired` 达到 `failure_threshold`（默认 3）后打开，`recovery_timeout`（默认 30s）内直接走兜底。
- **half-open**：冷却到期后允许探测；成功关闭，失败重新计时。
- 已知简化：half-open 状态下并发请求可能同时探测；MVP 接受这一点并在文档中明确记录，测试覆盖打开、半开恢复与失败重新计时；生产版可加单飞（single-flight）探测。

### 5.5 为什么只在显式浏览器信号兜底

- 兜底路径贵：真实浏览器有启动、内存、CPU 和上下文切换成本，公开基准里用 50ms 模拟启动就能看到吞吐差异；真实 Chromium 单次启动在这个 Demo 里约 2s 量级。
- 如果 401、非法 JSON、超时都兜底，会掩盖签名/契约/网络问题，并让浏览器容量被非浏览器流量淹没。
- 因此把"站点要求浏览器"建模成显式类型：`ChallengeRequired`、`BrowserRequired`，以及 target 适配器显式声明的 `requires_browser`；路由器只对这些信号放行升级。

### 5.6 真实 Chromium 与 Canvas 场景

`demo/mock_server.py` 增加 `u1007`（`CANVAS_USER`）：

1. 快路径签名请求 `/api/profile?user_id=u1007`，验签通过后返回 `200 text/html` 的 Canvas 页面壳。
2. 页面 JS 在 `<canvas id="profile-canvas">` 上绘制图案，用 `getImageData` 计算像素校验和。
3. 页面带 `X-Render-Mode: canvas` 与 `X-Canvas-Checksum` 请求 `/webgui/profile?user_id=u1007`；该端点缺少渲染头直接返回 `403 render_required`。
4. 页面拿到 profile JSON 后设置 `window.__ATLAS_RESULT__` 与 `window.__ATLAS_READY__`。
5. `PlaywrightChromiumBackend` 打开页面，等待就绪钩子并读取结果，`BrowserEngine` 返回 `EngineResult(engine="browser")`；raw 保存原始 payload（含 `"rendered_with": "canvas"`），治理产出 Grace 的 clean 记录。

边界：`PlaywrightChromiumBackend` 的等待/读取钩子默认契约是面向本地 mock 页面的；真实站点需要站点适配器提供自己的等待条件与提取逻辑。浏览器解决运行时环境，不自动完成数据映射；公开仓不包含任何真实站点选择器或反检测逻辑。

---

## 6. 错误模型

| 错误 | 触发 | Fetch 内部重试 | Router 兜底 | 任务结果 |
|---|---|---|---|---|
| `FetchError` | 非重试 4xx（含 401、普通 403）、其他请求错误 | 否 | 否 | failed |
| `RetryableFetchError` | 429、5xx、连接/超时（重试耗尽后抛出） | 是 | 否 | failed |
| `ChallengeRequired` | 快路径 403 + challenge 标记 | 否 | 是 | 兜底成功则 succeeded |
| `BrowserRequired` | 快路径 2xx + HTML 渲染壳 | 否 | 是 | 兜底成功则 succeeded |
| `EngineError` | 快路径 200 但 JSON 契约非法 | 否 | 否 | failed |
| `EngineUnavailable` | 浏览器后端失败（缺 Playwright/浏览器、导航超时、HTML 无结果、HTTP >= 400、非法 JSON） | — | 已是兜底 | failed |
| `ValidationError` | 治理契约不满足 | — | — | failed（raw 仍保留） |
| `BindingConflict` | 身份/账号/指纹/代理重复绑定 | — | — | 启动阶段直接失败 |
| `StorageError` | 存储打开、写入、读取失败 | — | — | 抛出并使任务/启动失败 |

错误类型集中在 `collector/core/errors.py`，由各层显式抛出；调度器只在任务边界兜底 `Exception`，记录错误并隔离失败。

---

## 7. 并发与线程模型

| 组件 | 状态 | 并发安全性 |
|---|---|---|
| `Scheduler` | `queue.Queue`、worker 线程、`threading.Event` | 队列自带线程安全；`submit` 队列满时抛 `queue.Full`；`drain` 用 `task_done`/`join`；`finally` 保证指标与 `task_done` |
| `IdentityPool` | `queue.Queue[Identity]` | 租约上下文管理器在 `finally` 归还；`Identity` 为 frozen dataclass |
| `BindingRegistry` | 字典 + `threading.Lock` | 注册时检查 identity/account/fingerprint/proxy 唯一性 |
| `TokenBucket` | 令牌数 + 时间戳 + 锁 | 持锁计算、锁外 sleep，避免睡眠时占锁 |
| `CircuitBreaker` | 失败计数、打开时间 + 锁 | 状态查询与记录均加锁；half-open 并发探测为已知简化 |
| `Metrics` | 计数器、观测列表、仪表 + 锁 | `snapshot` 复制数据后计算分位 |
| `SqliteStore` | 单连接 + 写锁 | `check_same_thread=False`，所有读写串行化；WAL 模式；`close` 幂等 |
| `JsonlStore` | 文件追加 + 实例锁 | 单进程多线程安全；不保证多进程并发写 |
| `PlaywrightChromiumBackend` | 每次 `fetch_json` 自建 `sync_playwright` + 浏览器实例 | 无跨调用共享状态，可被多个 worker 同时调用；每实例启动/关闭自己的 Chromium（代价高，生产应换上下文池/专用线程） |
| `SimulatedBrowserBackend` | 配置 + 无状态 transport 调用 | 可并发调用；`urllib` 传输本身无共享会话 |
| `MockHTTPServer` | 每连接一线程 | `daemon_threads=True`，`request_queue_size=128`，handler 开启 `TCP_NODELAY`（见压测文档） |
| `MockSigner` / `MockHTTPServer` 验签 | 无状态 | 并发调用安全 |

调度器 worker 是非 daemon 线程，`close()` 会先 `drain()` 再停止并 join，避免丢任务。任务异常不会终止 worker；每个任务独立记录 `status/attempts/error/engine`。

---

## 8. 数据模型与存储

### 8.1 raw / clean 分离

- **raw**：远端响应的不可变快照，追加写；保留 `task_id`、最终 `url`、`status`、`payload`、`fetched_at` 和 `engine` 来源。
- **clean**：治理后的派生数据，按 `user_id` upsert；可重放原始数据重新生成。
- `raw` 在治理之前写入：即使 payload 非法，原始响应和来源仍然可追溯。Canvas 场景中 raw payload 额外保留 `rendered_with: "canvas"`，clean 仍是标准字段。

### 8.2 SQLite schema

```sql
CREATE TABLE IF NOT EXISTS raw (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    url TEXT NOT NULL,
    status INTEGER NOT NULL,
    payload TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    engine TEXT NOT NULL DEFAULT 'unknown'
);

CREATE TABLE IF NOT EXISTS clean (
    user_id TEXT PRIMARY KEY,
    nickname TEXT NOT NULL,
    bio TEXT NOT NULL,
    followers INTEGER NOT NULL,
    cleaned_at REAL NOT NULL
);
```

### 8.3 前向迁移与幂等

- 打开已有数据库时用 `PRAGMA table_info(raw)` 检查 `engine` 列；旧库缺少该列时执行 `ALTER TABLE raw ADD COLUMN engine TEXT NOT NULL DEFAULT 'unknown'`，不丢历史数据。
- `SQLite` 连接启用 `journal_mode=WAL`、`synchronous=NORMAL`；`PRAGMA` 设置和建表在初始化阶段完成。
- `SqliteStore.close()` 幂等；`CollectorApp.close()` 幂等。
- `JsonlStore` 提供同样的小接口（`save_raw`、`save_clean`、`count_raw`、`count_clean`、`fetch_clean`、`close`），便于本地调试与对比。

---

## 9. 指标字典

| 指标 | 类型 | 含义 | 产生位置 |
|---|---|---|---|
| `tasks.submitted` | counter | 已入队任务数 | `Scheduler.submit` |
| `tasks.started` | counter | 开始执行的任务数 | `Scheduler._worker` |
| `tasks.succeeded` / `tasks.failed` | counter | 任务成功 / 失败数 | `Scheduler._worker` |
| `tasks.latency` | latency | 任务执行耗时（含失败任务） | `Scheduler._worker` |
| `queue.depth` | gauge | 当前队列深度 | `Scheduler.submit` / worker `finally` |
| `fetch.requests` | counter | Transport 返回响应的次数（含 4xx/5xx） | `FetchClient.get` |
| `fetch.retryable` | counter | 可重试 HTTP 状态（429 / 5xx）次数 | `FetchClient.get` |
| `fetch.retries` | counter | 实际安排的重试次数 | `FetchClient.get` |
| `fetch.failures` | counter | 最终失败（非重试错误或重试耗尽） | `FetchClient.get` |
| `fetch.latency` | latency | 单次 Transport 尝试耗时（含失败尝试） | `FetchClient.get` |
| `engine.http.requests` | counter | 快路径实际尝试次数 | `DualEngineRouter.fetch` |
| `engine.http.success` | counter | 快路径成功次数 | `DualEngineRouter.fetch` |
| `engine.http.challenge` | counter | 快路径收到 `ChallengeRequired` 次数 | `DualEngineRouter.fetch` |
| `engine.http.browser_required` | counter | 快路径收到 HTML 壳（`BrowserRequired`）次数 | `DualEngineRouter.fetch` |
| `engine.http.bypassed` | counter | target 声明 `requires_browser` 跳过 HTTP 的次数 | `DualEngineRouter.fetch` |
| `engine.http.error` | counter | 快路径其他错误次数 | `DualEngineRouter.fetch` |
| `engine.http.short_circuit` | counter | 因熔断打开跳过快路径的次数 | `DualEngineRouter.fetch` |
| `engine.http.latency` | latency | 快路径成功尝试耗时 | `DualEngineRouter.fetch` |
| `engine.fallback.used` | counter | 实际进入兜底的次数（含 challenge、HTML 壳、声明跳过、熔断短路） | `DualEngineRouter.fetch` |
| `engine.browser.requests` | counter | 兜底尝试次数 | `DualEngineRouter.fetch` |
| `engine.browser.success` / `engine.browser.error` | counter | 兜底成功 / 失败次数 | `DualEngineRouter.fetch` |
| `engine.browser.latency` | latency | 兜底成功尝试耗时 | `DualEngineRouter.fetch` |
| `governance.valid` / `governance.invalid` / `governance.duplicates` | counter | 治理结果计数 | `GovernancePipeline` |

说明：`engine.*.latency` 只统计成功尝试；`fetch.latency` 与 `tasks.latency` 覆盖尝试/任务的完整耗时。真实 Chromium 的启动和页面执行时间计入 `engine.browser.latency`；Playwright 传输不经过 `FetchClient`，所以不计入 `fetch.requests`。

---

## 10. 扩展点

| 契约 | 位置 | 公开实现 | 生产替换 | 影响范围 |
|---|---|---|---|---|
| `Signer` | `collector/signing/base.py` | `MockSigner`（HMAC-SHA256 + 时间戳窗口） | 私有签名适配器 | 仅请求管线入参；路由器/治理/存储不变 |
| `Transport` | `collector/fetch/transport.py` | `UrllibTransport`（忽略环境代理） | 连接池化 HTTP 客户端 / 自定义 TLS 栈 | 仅 `FetchClient` |
| `BrowserBackend` | `collector/engines/browser.py`、`playwright_browser.py` | `SimulatedBrowserBackend`、可选 `PlaywrightChromiumBackend` | 浏览器上下文池 / 站点页面适配器（自定义 ready/result 钩子） | 仅 `BrowserEngine` |
| `Storage` | `collector/storage/base.py` | `SqliteStore`、`JsonlStore` | PostgreSQL / 对象存储 + 仓库 | `CollectorApp` 与存储适配器 |
| 目标适配 | `collector/business/profile.py` | `ProfileTarget`（含 `browser_required_targets`） | 每站点一个 target adapter | `CollectorApp` 的任务/URL/标记构造 |
| 指标导出 | `collector/observability/metrics.py` | 进程内快照 + 文本报告 | Prometheus / OpenTelemetry exporter | `Metrics` 接口 |
| 编排 | `collector/orchestration/scheduler.py` | 线程池 + 有界队列 | 分布式队列 / 任务图调度 | `CollectorApp` 提交接口 |
| 熔断策略 | `collector/engines/breaker.py` | 计数阈值 + 冷却 + 半开探测 | 自适应策略 / 单飞探测 | `DualEngineRouter` 构造参数 |

---

## 11. Demo 场景

| 用户 | 服务端行为 | 客户端路径 | 预期结果 |
|---|---|---|---|
| `u1001` / `u1003` / `u1005` | 正常返回 profile | `HttpEngine` | succeeded，`engine=http` |
| `u1002` | 前两次返回 503（`Retry-After: 0`），第三次成功 | `HttpEngine` → `FetchClient` 重试 2 次 | succeeded；任务 `attempts=1`，`fetch.retries=2` |
| `u1004` / `u1006` | 快路径 403 `challenge_required`；需浏览器令牌 | `HttpEngine` → `ChallengeRequired` → `BrowserEngine` | succeeded，`engine=browser` |
| `u_bad` | 返回 200，但 `followers` 非整数、缺少昵称 | `HttpEngine` 成功；治理 `ValidationError` | failed；raw 仍保存，clean 不写入 |
| `u1007`（`--with-canvas`） | 签名后返回 `200 text/html` Canvas 壳；页面 JS 绘制 Canvas、带渲染头请求 `/webgui/profile` | `HttpEngine` → `BrowserRequired` → `BrowserEngine` | 默认模拟后端：failed（`EngineUnavailable`）；Playwright 后端：succeeded，`engine=browser`，raw 含 `rendered_with=canvas` |

默认 7 个任务的结果：**6 succeeded / 1 failed；raw=7，clean=6；http 尝试 7、成功 5、challenge 2、兜底 2**。

真实 Chromium 跑 `--with-canvas` 的 8 个任务：**7 succeeded / 1 failed；raw=8，clean=7；http 尝试 8、成功 5、challenge 2、browser_required 1、兜底 3**。其中 3 个浏览器兜底各启动一个全新 headless Chromium；单次本机运行 `engine.browser.latency` 约 p50 2.1s / max 2.7s，仅作成本量级参考。

---

## 12. 架构守护

`tests/test_architecture.py` 定义 rank 表并把每个 `collector/*` 包映射到层；测试遍历源码 AST，任何向上导入（例如 `fetch` 导入 `engines`、`engines` 导入 `app`）都会失败。新增层时必须同时更新 rank 表与文档，避免架构悄悄退化。

`tests/test_playwright_browser.py` 中的 3 个真实 Chromium 集成用例位于同一个测试类，缺少 Playwright 或可启动浏览器时按类整体 `SkipTest`；其余 103 个测试在默认零依赖环境下运行。CI 工作流保持零依赖安装，未安装 Playwright 时汇总为 `Ran 103 tests ... OK (skipped=1)`（同属一类的 3 个用例记为 1 条 skip 记录）；本机安装 Playwright + Chrome 时实测 `Ran 106 tests ... OK`。
