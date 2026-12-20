# 设计决策记录（ADR）

记录公开 MVP 里几个"为什么这样设计"的决定。每条都包含背景、决策和代价；面试时可以直接按这个结构讲取舍。

---

## ADR-001 双引擎，而不是所有请求都走浏览器

**背景**：浏览器能覆盖最复杂的页面（DOM/JS/Canvas/WebGL/XHR），但启动、内存和 CPU 成本高；纯 HTTP 快、便宜，但遇到站点要求浏览器上下文或只返回 HTML 渲染壳时会失败。

**决策**：默认走签名 HTTP 快路径；只有显式浏览器信号才升级到 `BrowserEngine`：`ChallengeRequired`（403 challenge）、`BrowserRequired`（2xx HTML 渲染壳）以及 target 适配器声明的 `requires_browser`。两条路径实现同一个 `Engine` 协议，由 `DualEngineRouter` 统一路由并分别记录指标。浏览器兜底有默认零依赖模拟器和可选真实 Chromium（`PlaywrightChromiumBackend`）两种实现。

**后果**：

- 大多数普通请求保持低成本、高吞吐；
- 浏览器成本只花在真正需要的请求上；
- 两条路径的延迟、成功率、兜底率与触发原因（challenge / HTML 壳 / 声明跳过）可以分别观测；
- 代价是需要维护两种引擎和一套路由/熔断逻辑。公开基准显示，25% 受保护流量 + 50ms 模拟启动就会显著拉低吞吐（见 `benchmarking.md`），这正说明兜底率必须是核心 SLI；真实 Chromium 兜底单次启动约 2s 量级，更说明不能全局上浏览器。

---

## ADR-002 兜底只由显式浏览器信号触发，而不是"快路径失败就兜底"

**背景**：如果任何失败都升级到浏览器，实现最简单，但会把签名错误、数据契约错误、网络抖动全部掩盖掉，并让昂贵的浏览器容量被非浏览器流量淹没。

**决策**：

- `HttpEngine` 把 `403` 且响应 JSON 的 `error` 为 `challenge_required` / `challenge` 映射为 `ChallengeRequired`；
- `HttpEngine` 把 `2xx` HTML 渲染壳映射为 `BrowserRequired`：`Content-Type` 为 `text/html` / `application/xhtml+xml`，或没有声明 JSON 时响应体以 `<!doctype html>` / `<html` 开头；
- `401`、普通 `403`、其他 4xx → `FetchError`，不兜底；
- `200` 但 JSON 契约非法（包括 `Content-Type: application/json` 下的坏数据/HTML）→ `EngineError`，不兜底；
- `429` / `5xx` / 连接错误由 `FetchClient` 重试，耗尽后也不兜底；
- target 适配器可通过 `ProfileTarget(browser_required_targets=...)` 显式声明某些资源需要浏览器；路由器跳过 HTTP 并用 `engine.http.bypassed` 计数；
- `DualEngineRouter` 只捕获 `ChallengeRequired` 与 `BrowserRequired` 并调用兜底引擎。

**后果**：

- 失败原因保持可诊断，Bug 不会被兜底"治好"；
- 浏览器容量只服务真正的浏览器需求；
- 代价是必须把"需要浏览器"的语义显式建模成错误类型和 target 标记，并让 `FetchClient` 支持 `allow_statuses=(403,)` 以便检查挑战响应体；
- HTML 识别规则故意保守：声明 `application/json` 的坏响应仍是契约错误，只有明确 HTML 标签/文档前缀才升级，避免把上游错误页一律交给浏览器。

---

## ADR-003 快路径熔断器

**背景**：如果某段时间目标站点对所有快路径请求都返回挑战或 HTML 壳，继续"先试快路径再兜底"会在每个任务上浪费一次必败的往返。

**决策**：给快路径加一个简单的熔断器：连续失败/挑战/`BrowserRequired` 达到阈值（默认 3）后打开；冷却期（默认 30s）内直接走兜底；冷却到期进入半开，允许探测，成功关闭，失败重新计时。兜底引擎本身不熔断，失败直接向上抛出。

**后果**：

- 全浏览器流量下省掉无意义的快路径尝试；
- 普通流量中偶发挑战不会误伤（成功会清零失败计数）；
- 已知取舍：半开状态允许多个并发探测；MVP 不做单飞并在文档中明确记录；测试覆盖打开、半开恢复与失败重新计时；
- 冷却时间与阈值目前是构造参数，尚未做成按站点自适应。

---

## ADR-004 1:1:1 身份绑定 + 身份租约池

**背景**：长会话采集里，账号、浏览器/客户端指纹、出口 IP 一旦串用，轻则会话异常，重则整批身份被关联。业务代码不应该自己记得"这个请求该用哪个身份"。

**决策**：

- `BindingRegistry` 强制 `identity`、`account`、`fingerprint`、非空 `proxy_url` 各自唯一；
- 空字符串代理表示直连，允许多个身份共享（不占用出口资源）；
- `IdentityPool` 用队列管理身份，任务开始 `lease()`、结束 `finally` 归还；一个任务从头到尾只使用同一个 `Identity`；
- `MockSigner` 把 `identity_id` 纳入签名载荷，mock 服务端也校验，身份与签名绑定。

**后果**：

- 重复绑定在启动阶段就失败（`BindingConflict`），不进入流量阶段；
- 任务内身份不会漂移；
- 代价：注册表与池都在内存里，单进程有效；生产版需要持久化唯一约束（数据库/配置下发）与分布式租约（带 TTL 和心跳）。公开 demo 的代理 URL 只是占位，`UrllibTransport` 与 Playwright 后端都不拨号。

---

## ADR-005 有界队列 + 阻塞提交作为背压

**背景**：采集生产者通常比消费者快；无界队列会把内存和延迟一起拖垮，最后表现为"进程活着但什么都不出结果"。

**决策**：

- `Scheduler` 使用 `queue.Queue(maxsize=queue_size)` 和固定数量 worker；
- `submit(task, timeout=5.0)` 在队列满时阻塞，超时抛 `queue.Full`，把压力显式传回生产者；
- worker 以任务为边界捕获所有异常，失败任务记录 `status/error`，不影响其他任务；
- `drain()` 用 `task_done`/`join` 等待全部任务完成；`close()` 先排空再停止 join；指标更新和 `task_done` 放在 `finally`。

**后果**：

- 内存占用有上界，背压可见；
- 单个任务失败不会终止 worker；
- 代价：生产者需要处理 `queue.Full`（重试/降速/拒绝）；当前没有优先级队列、延迟队列和任务持久化；线程模型适合单进程 MVP，不是分布式调度器。

---

## ADR-006 raw/clean 分离 + engine 溯源 + 前向迁移

**背景**：解析规则会变；如果只存治理后的数据，规则出错时无法回放。出现双引擎后，还需要知道每条原始数据由哪条路径产生。

**决策**：

- raw 是追加写的不可变快照，在治理之前落库；clean 是按 `user_id` upsert 的派生表；
- `raw` 表记录 `engine` 字段（`http` / `browser`）；任务因治理失败时 raw 仍保留，`task.result` 也会保留 `EngineResult` 以便汇总来源；
- `SqliteStore` 打开旧库时检查 `PRAGMA table_info(raw)`，缺 `engine` 列则执行 `ALTER TABLE ... ADD COLUMN engine TEXT NOT NULL DEFAULT 'unknown'`；
- `JsonlStore` 实现同一接口，便于调试和对比。

**后果**：

- 治理规则可以重放 raw 重建 clean；
- 可以按 `engine` 统计兜底比例与数据分布；
- 代价：raw 会占用更多空间；当前没有保留策略/归档；clean 表 schema 固定，只适合 demo 的 profile 契约（Canvas 页面的 `rendered_with` 只保留在 raw payload 中）。

---

## ADR-007 敏感能力接口化，公开仓只带模拟器与通用浏览器适配器

**背景**：完整项目里最有价值的部分（生产签名 SDK、TLS/JA3 指纹模板、反检测补丁、验证码求解器、站点知识库、真实代理/账号）不适合公开，但工程能力需要能展示、能运行、能测试。

**决策**：

- 把敏感能力放在契约后面：`Signer`、`Transport`、`BrowserBackend`、`Storage`、`ProfileTarget`；
- 公开仓提供 `MockSigner`（HMAC-SHA256 over canonical URL + 时间戳 + identity）、`UrllibTransport`、`SimulatedBrowserBackend`、可选的通用 `PlaywrightChromiumBackend`（普通 headless Chromium，无隐身/反检测）、SQLite/JSONL 存储和一个 mock target；
- mock 站点只绑定 `127.0.0.1`，使用合成数据，覆盖正常、重试、challenge、HTML/Canvas WebGUI、非法数据五类场景；
- 文档明确说明"生产站点适配器/签名 SDK 在私有仓"，不暗示公开仓能绕过任何真实站点。

**后果**：

- 面试官可以直接运行、读代码、跑测试和基准，也能看到真实 Chromium 如何处理 Canvas 页面；
- 核心能力边界清晰，仓库可以安全公开；
- 代价：公开基准测到的是本地模拟链路；模拟浏览器的 50ms 启动延迟是人为设定，不能当作真实 Chromium 性能；真实 Chromium 的页面钩子是 mock 契约，真实站点仍需站点适配器。

---

## ADR-008 默认核心零运行时依赖 + 可选 `[browser]` extra

**背景**：作品集项目的第一道门槛是"能不能马上跑起来"；大量依赖、二进制浏览器和模型权重会拖慢克隆、CI 和审阅。但真实 Canvas/WebGUI 页面又确实需要真实浏览器，不能永远只用模拟器。

**决策**：

- 默认安装与 `collector/`、`demo/`、`benchmarks/`、`tests/` 的零依赖路径只使用 Python 3.10+ 标准库（`http.server`、`urllib`、`sqlite3`、`threading`、`queue`、`unittest`、`ast` 等）；
- 在 `pyproject.toml` 提供可选依赖 `[project.optional-dependencies] browser = ["playwright>=1.40"]`；
- `PlaywrightChromiumBackend` 懒加载 `playwright`，真实 Chromium 集成测试在缺少 Playwright/浏览器时自动跳过；
- 默认 CI 仍只做零依赖安装，运行 103 个测试；3 个真实浏览器集成用例同属一类，缺少 Playwright/浏览器时整体跳过（unittest 汇总为 `OK (skipped=1)`）。

**后果**：

- `python -m demo.run_demo` 无需安装依赖；
- 想验证真实 Chromium 的人可以 `pip install -e ".[browser]"` + `python -m playwright install chromium`，或 `--browser-channel chrome` 复用本机 Chrome；
- 代价：没有连接池、HTTP/2、异步 IO、结构化追踪；`UrllibTransport` 每次请求新建连接，性能上限受标准库与 GIL 限制；
- 生产替换点已经留好：`Transport`、`BrowserBackend`、`Storage`、`Metrics` 均可独立替换。

---

## ADR-009 CollectorApp 组合根 + 架构守护测试

**背景**：分层架构最容易在"就加一行 import"里腐化；只在文档里画分层图没有约束力。

**决策**：

- 新增 `collector/app.py` 作为唯一组合根：`CollectorApp` 负责装配身份池、签名器、客户端、双引擎、治理、调度器和存储；`demo/run_demo.py` 只负责 mock 站点生命周期和输出；
- 新增 `tests/test_architecture.py`：给每个包分配 rank，解析源码 AST（含相对导入），断言"只能向下导入"；
- 依赖方向写进 `docs/architecture.md`。

**后果**：

- 新增层或跨层依赖必须显式更新 rank 表，代码评审能看见；
- 替换存储/引擎/签名器只需要改组合根或构造参数；
- 代价：rank 表是人工维护的，新包如果忘了登记，测试会直接失败提示。

---

## ADR-010 真实 Chromium 采用"可选后端 + 页面钩子"，每请求独立实例

**背景**：Canvas/WebGL/复杂 WebGUI 页面在纯 HTTP 或补环境方案下拿不到运行时状态，必须让真实浏览器执行页面。但在公开仓里直接引入 Playwright 和浏览器二进制会破坏零依赖体验；把浏览器指纹、反检测或站点脚本放进公开仓又会越过脱敏边界。

**决策**：

- 新增 `PlaywrightChromiumBackend` 实现 `BrowserBackend`，放在可选 extra 后面并懒加载；
- 只启动普通 headless Chromium，不使用 stealth patch、指纹伪装、验证码求解或真实 Profile；
- 本轮"每次兜底新建 Playwright + Chromium 实例，用完关闭"，不做跨线程共享或浏览器池，换取线程安全与无泄漏；
- 页面数据提取使用可配置的页面钩子：`ready_expression`（默认 `window.__ATLAS_READY__ === true`）与 `result_expression`（默认 `window.__ATLAS_RESULT__`）；JSON 响应则直接返回网络响应体；
- 本地 mock 的 `u1007` 页面用 Canvas 像素校验和 + 渲染头请求 `/webgui/profile`，证明数据只在页面运行时出现。

**后果**：

- 默认安装仍零依赖，真实 Chromium 仅在显式选择 `--browser-backend playwright` 时使用；
- 每个测试/演示者都能复现真实浏览器切换，且仓库不包含浏览器二进制或站点知识；
- 代价：每次浏览器兜底启动成本高（本机单次运行约 2s 量级），并发高时会启动多个 Chromium；页面钩子默认值只适用于 mock 页面，真实站点需要自定义适配器；生产应改为浏览器上下文池/专用浏览器工作线程，并单独度量内存与启动成本。
