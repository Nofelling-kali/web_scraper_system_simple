# 面试速查笔记

> 这是给自己看的面试提纲，不是项目功能说明。原则：**只声称公开仓能复现的东西；私有项目的经验可以定性讲，具体数字以私有仓的原始记录为准。**

---

## 1. 30 秒介绍

> "这是我做的一个 Web 采集平台的公开脱敏 MVP，核心是**双引擎 + 十三层**。快路径走签名 HTTP，只有站点明确返回 challenge 或 HTML/渲染壳，或者目标适配器声明需要浏览器时，才由路由器升级到浏览器兜底；默认用零依赖模拟器演示挑战令牌流程，也提供可选的 Playwright 真实 Chromium 后端来跑本地 Canvas/WebGUI 页面。周边有 1:1:1 身份绑定、有界队列背压、数据治理 raw/clean 分离、SQLite 前向迁移、分引擎指标，以及 106 个测试（103 个零依赖 + 3 个可选真实 Chromium 集成）和压测脚本。默认安装零运行时依赖，只打 `127.0.0.1` mock 站点，可以直接跑 demo、测试和基准。"

## 2. 2 分钟介绍（按调用链讲）

1. **入口**：`demo/run_demo.py` 只做表现层——启动 `127.0.0.1` mock 站点，构造 `CollectorApp`，提交用户列表并打印。
2. **组合根**：`CollectorApp` 是唯一装配点，把 Business（`ProfileTarget`，可声明 `browser_required_targets`）、Orchestration（`Scheduler`）、Operations（`BindingRegistry` + `IdentityPool`）、双引擎（`HttpEngine` / `BrowserEngine` / `DualEngineRouter` / `CircuitBreaker`）、Fetch（`FetchClient`：签名→令牌桶→Transport→重试）、Governance、Storage、Metrics 接起来；`browser_backend` 选择 `SimulatedBrowserBackend` 或 `PlaywrightChromiumBackend`。
3. **执行**：任务进有界队列；worker 租一个身份；路由器默认先走 HTTP，遇到 `403 challenge_required`（`ChallengeRequired`）、`200` HTML 渲染壳（`BrowserRequired`）或 target 的 `requires_browser` 标记才走浏览器兜底；`EngineResult` 带 `engine` 来源返回。
4. **数据**：raw 先落库（带来源），治理失败也保留；clean 按 `user_id` upsert。
5. **保障**：`tests/test_architecture.py` 用 AST 检查导入方向，`benchmarks/bench.py` 对比池化/冷启动/双引擎，CI 跑 Python 3.10–3.12；真实 Chromium 集成测试在缺少 Playwright/浏览器时自动跳过。

## 3. 演示顺序（如果面试官愿意看屏幕）

```powershell
# 默认 7 个任务（零依赖，模拟浏览器后端）
python -m demo.run_demo

# 模拟后端 + Canvas 用户：u1007 应明确失败（EngineUnavailable），证明模拟器不伪造渲染结果
python -m demo.run_demo --with-canvas

# 可选：真实 Chromium 跑 8 个任务（需要 Playwright；本机可复用 Chrome）
python -m demo.run_demo --browser-backend playwright --browser-channel chrome --with-canvas

python -m unittest discover -s tests -t . -v
python -m benchmarks.bench --requests 500
```

重点指出：

- 默认 Demo：`u1004` / `u1006` 是 `engine=browser`，其余成功任务是 `engine=http`；
- `u_bad` 是 `failed` 但 `raw=7`、`clean=6`：原始数据保留，坏数据不污染 clean；
- `u1002` 的 `attempts=1` 但 `fetch.retries=2`：重试发生在 HTTP 层，不是任务层；
- 默认指标：`engine.http.challenge=2`、`engine.fallback.used=2`、`engine.browser.success=2`；
- 真实 Chromium + `--with-canvas`：8 个任务 7 成功 / 1 失败（`u_bad`），`u1007` 为 `engine=browser`，raw payload 带 `rendered_with="canvas"`，`raw=8`、`clean=7`，`engine.http.browser_required=1`、`engine.fallback.used=3`、`engine.browser.success=3`；
- `--with-canvas` 配默认模拟后端时，`u1007` 的 `HttpEngine` 收到 HTML 壳触发 `BrowserRequired` 并兜底，但模拟器不执行 JS/Canvas，最终以 `EngineUnavailable` 失败；这是刻意的诚实失败，不是 Bug。

代码阅读顺序建议：`CollectorApp` → `engines/router.py` → `engines/breaker.py` → `engines/http.py` → `engines/browser.py` → 可选 `engines/playwright_browser.py` → `orchestration/scheduler.py` → `fetch/client.py` → `identity/` → `storage/sqlite.py` → `tests/test_architecture.py`。

---

## 4. 可以讲深的故事

### 故事 A：双引擎兜底、显式触发与成本控制

**S（背景）**：只走 HTTP，遇到站点要求浏览器的挑战或只返回 HTML 渲染壳（JS/Canvas/XHR）时就失败；全部走浏览器，成本和延迟又太高。

**T（任务）**：在成功率与成本之间做显式路由，让兜底行为可观测、可测试，同时避免把普通错误都甩给浏览器。

**A（行动）**：

- 抽象 `Engine` 协议，`HttpEngine` 包装 `FetchClient`，`BrowserEngine` 包装 `BrowserBackend`；
- `HttpEngine` 只把 `403 + challenge_required/challenge` 映射成 `ChallengeRequired`，把 `2xx` HTML 渲染壳（`text/html` / `application/xhtml+xml`，或未声明 JSON 且响应体以 `<!doctype html>` / `<html` 开头）映射成 `BrowserRequired`；target 适配器还可用 `requires_browser` 声明已知浏览器页面，路由器记录 `engine.http.bypassed` 并直接走兜底；
- 401、普通 403、非法 JSON、重试耗尽都不兜底，避免掩盖 Bug 或浪费浏览器容量；
- 给快路径加熔断：连续失败/挑战/`BrowserRequired` 达阈值后直接走兜底，冷却后半开探测；兜底本身不熔断；
- 每个引擎分别记录请求数、成功、挑战、HTML 触发、声明跳过、错误、延迟分位；兜底率 = `engine.fallback.used / tasks.submitted`；
- 兜底默认用 `SimulatedBrowserBackend`（零依赖，模拟 50ms 启动，不执行 JS）；可选 `PlaywrightChromiumBackend` 懒加载 Playwright，启动普通 headless Chromium 执行页面；每次兜底独立实例，线程安全、无泄漏，代价是启动慢（生产应改上下文池）；
- 本地 mock 增加 `u1007` Canvas 场景：HTML 壳里的 JS 在 `<canvas>` 上绘制、用 `getImageData` 算校验和，再带 `X-Render-Mode: canvas` 与 `X-Canvas-Checksum` 请求 `/webgui/profile`（缺头返回 403）。真实 Chromium 等 `window.__ATLAS_READY__ === true` 后读取 `window.__ATLAS_RESULT__`，走完 `Governance` 与存储，raw 保留 `rendered_with="canvas"`。

**R（结果）**：

- 默认 Demo（零依赖）：7 个任务，6 成功 / 1 失败；5 次快路径成功 + 2 次 challenge → 2 次兜底成功；raw=7，clean=6；
- 模拟后端 + `--with-canvas`：8 个任务，6 成功 / 2 失败（`u_bad` 治理失败，`u1007` 兜底 `EngineUnavailable`）；`engine.http.browser_required=1`、`engine.fallback.used=3`、`engine.browser.success=2`、`engine.browser.error=1`；raw=7，clean=6；
- 真实 Chromium（本机 Chrome 通道）+ `--with-canvas`：8 个任务，7 成功 / 1 失败；`u1007` 成功且 `engine=browser`；`engine.http.browser_required=1`、`engine.fallback.used=3`、`engine.browser.success=3`；raw=8，clean=7；单次本机运行 3 次浏览器兜底每次约 2s 量级（只作成本量级参考，不是正式基准）；
- 基准（回环 mock，500 请求/行，仅模拟后端）：纯快路径并发 4 约 1282.6 req/s；25% 受保护流量（每次兜底模拟 50ms 启动）时，并发 1 只有 35.2 req/s，并发 8 到 395.6 req/s，p95 仍在约 74ms。说明**兜底率与兜底启动成本是成本驱动器**，真实 Chromium 的启动成本更高，更不能全局上浏览器；
- 测试覆盖：`ChallengeRequired` / `BrowserRequired` / 声明跳过 / 熔断打开与恢复 / 兜底失败计数，以及 3 个可选真实 Chromium 集成（Canvas 经路由器、会话挑战经路由器、`CollectorApp` 记录 Canvas 来源）。

**可能的追问**：

- *为什么 429 不兜底？* 429/5xx 是瞬时故障，重试（尊重 `Retry-After`）更便宜；浏览器不是重试器。
- *为什么普通 403 不兜底？* 只有带 challenge 标记的 403 才是"站点要求浏览器"的正信号；普通 403 可能是权限或签名问题，兜底会掩盖 Bug 并浪费浏览器容量。
- *为什么 HTML 壳兜底，但坏 JSON 不兜底？* HTML 壳是正向的渲染需求信号；而 `application/json` 下的坏数据是契约问题，应先修解析或接口。
- *为什么熔断的是快路径，不是兜底？* 连续挑战/HTML 壳意味着站点这段时间要求浏览器，再试快路径只是浪费一跳；兜底是最终手段，失败应该直接暴露。
- *半开状态并发探测怎么办？* 公开 MVP 接受并发探测并在文档写明；生产版可以加 single-flight。
- *怎么防止兜底风暴？* 只对显式浏览器信号兜底 + 快路径熔断 + 监控兜底率与触发原因；生产还可以对兜底引擎加独立并发上限、队列和浏览器上下文池。

### 故事 B：并发、身份一致性与数据可回放

**S**：长会话采集里常见三类事故：身份串用导致整批关联；队列无界把内存拖垮；只存清洗后数据，规则出错无法回放。

**T**：让状态有边界、身份不漂移、原始数据可追溯。

**A**：

- `BindingRegistry` 强制 identity / account / fingerprint / 非空 proxy 各自唯一（空 proxy 表示直连，可共享），冲突在启动阶段抛 `BindingConflict`；
- `IdentityPool` 用队列租约，任务在 `finally` 归还，任务内始终使用同一 `Identity`；`MockSigner` 把 `identity_id` 纳入签名，服务端校验；
- `Scheduler` 有界队列 + 固定 worker；`submit` 满时阻塞/超时抛 `queue.Full`，把背压传回生产者；任务异常只影响自己，`task_done` 和指标在 `finally` 里；
- raw 在治理之前写入，带 `engine` 来源；clean 按 `user_id` upsert；旧 SQLite 库通过 `PRAGMA table_info` + `ALTER TABLE` 前向迁移 `engine` 列；
- `tests/test_architecture.py` 用 AST 检查模块只能向下依赖，防止分层腐化。

**R**：默认 demo 里 7 条 raw / 6 条 clean；坏数据任务失败但原始数据可回放；真实 Chromium 的 Canvas 场景 raw 保留 `rendered_with="canvas"` 与 `engine="browser"`，clean 仍是标准 profile 字段；`engine` 来源可统计；迁移测试、背压测试、绑定冲突测试全部通过。

**生产血缘（定性）**：私有项目里把同样的池化/租约/背压模式用在了 Node worker 与浏览器环境池上：冷启动每次创建 JS 环境/浏览器上下文很贵，池化后吞吐显著提升，队列和指标用来发现 worker 饱和。**具体数字引用私有仓的压测原始记录，不要在公开场合背未核实的数字。**

### 故事 C：字节级排障——Windows cp936 与 UTF-8 的 P0

**S**：私有项目在 Windows 上，Python 网关通过 `subprocess.Popen(..., text=True)` 启动 Node worker，并读取它的 stdout/stderr。线上偶发"请求全部 3 秒超时"，但网关进程还活着、端口还在、健康检查正常。

**T**：解释"进程活着但链路不工作"，并给出永久修复。

**A**：

- 抓异常栈：`UnicodeDecodeError: 'gbk' codec can't decode byte 0x88 in position 82`；
- 定位：Node 输出 UTF-8 中文日志（`Worker 任务已取消`），Windows 下 `Popen(text=True)` 没有显式指定 `encoding`，默认按 cp936/gbk 解码；该中文串的 UTF-8 字节 `0x88` 不是合法 GBK 序列；
- 后果链：reader 线程抛异常退出 → worker 进程仍在运行 → Python 侧再也读不到响应 → 调用方等到 3 秒超时；健康检查只看进程存活，所以没有报警；
- 验证：`PYTHONUTF8=1` 下解码正常，请求恢复；
- 永久修复方案（未在私有仓合入，公开仓也不包含私有代码）：`Popen(..., text=True, encoding="utf-8", errors="replace")`，reader 循环捕获异常并上报状态，增加一条包含非 ASCII 日志的回归测试。

**R / 升华**：根因定位 + 临时绕过已验证；这件事说明**进程活着 ≠ 链路健康**，跨进程文本边界必须显式编码，reader/解析线程要有 supervision 和链路级健康信号（最近一次成功通信时间、读线程存活、待处理请求数）。

### 故事 D（简短加分）：配置覆盖链与契约测试

私有项目里出现过两个"契约"问题：`proxy=""` 想强制直连，但 `BrowserWorkflowSession.client` 仍用 `create_client(self.profile)` 建客户端，覆盖参数被忽略；另外签名参数虽然生成，但没有拼进最终 URL。

教训：配置覆盖要有明确优先级（显式参数 > 环境 > profile 默认），并且测试要断言**最终发出的 URL / 选择的出口**，不能只测函数返回值。公开仓里的对应体现是 `with_query_params`、`canonical_url`、`FetchClient.get(..., allow_statuses=...)` 以及 mock 服务端的验签/挑战契约测试。

### 故事 E（可选加分）：为什么真实 Canvas 页面必须用浏览器，以及边界

**S**：纯 HTTP 或"补环境"方案拿到的是 HTML 壳；Canvas 像素结果由页面 JS 在运行时计算，再由页面自己发起后续 XHR，静态解析或伪造响应既脆弱也不诚实。

**T**：在保持默认零依赖的同时，用可选真实浏览器跑通这类页面，并守住脱敏边界。

**A**：

- `HttpEngine` 对 `200 text/html` 抛 `BrowserRequired`，路由器只对此类显式信号升级；target 也可预先声明 `requires_browser` 省掉必败一跳；
- `PlaywrightChromiumBackend` 作为可选 `[browser]` extra 懒加载；每次调用独立 `sync_playwright` + 普通 headless Chromium，打开页面后等待可配置的 ready 表达式，读 result 表达式，序列化为 JSON 交给统一的 `BrowserEngine`；
- 只保留通用机制：不注入 stealth patch、不伪造指纹、不求解验证码、不包含站点脚本；页面钩子默认只服务本地 mock 页面，真实站点需要自定义适配器；
- 模拟后端保持诚实：没有 JS 引擎就报告 `EngineUnavailable`，不伪造 Canvas 成功。

**R**：本地 `u1007` 在真实 Chromium 下完成 Canvas 绘制、校验和请求与 profile 入库；在默认模拟后端下明确失败；3 个真实浏览器集成测试在缺少依赖时自动跳过，零依赖 CI 不受影响。**代价**：每次兜底启动一次 Chromium 约 2s 量级，生产应换浏览器上下文池并单独度量内存/CPU。

---

## 5. 高频追问

| 问题 | 回答要点 |
|---|---|
| 为什么还需要真实浏览器 / Playwright？ | 纯 HTTP 拿不到 Canvas/WebGL/复杂 WebGUI 的运行时状态；公开仓提供可选 `PlaywrightChromiumBackend`（懒加载、无隐身补丁）和本地 `u1007` Canvas 场景，默认安装仍零依赖、用明确标注的 `SimulatedBrowserBackend` |
| 模拟后端和真实 Chromium 的区别？ | 模拟后端只用纯 HTTP 复现 mock 的 challenge 令牌流程并模拟 50ms 启动，不执行 JS；真实 Chromium 执行页面 JS、Canvas 与 XHR。两者输出都带 `engine=browser`，但 raw payload 里 Canvas 页面有 `rendered_with="canvas"`，且模拟后端对 `u1007` 明确失败；文档和基准都把模拟值、真实浏览器开销分开表述 |
| 十三层为什么只实现了部分？ | 公开仓是脱敏 MVP：主干层可运行；Browser/CDP 提供协议 + 模拟器 + 可选普通 headless Chromium；CAPTCHA、Recon、Knowledge 用模拟流程或明确不包含；映射与状态见 README 与 `docs/architecture.md` |
| 怎么保证分层不腐化？ | `tests/test_architecture.py` 用 AST 检查导入方向，rank 表必须显式登记新包 |
| 怎么防止兜底风暴 / 成本失控？ | 只在显式信号（`ChallengeRequired` / `BrowserRequired` / target `requires_browser`）兜底；快路径熔断；监控 `engine.fallback.used / tasks.submitted`、`engine.http.challenge`、`engine.http.browser_required`；生产可加兜底并发上限与浏览器上下文池 |
| 为什么存储用 SQLite？并发写？ | 零依赖、单机；WAL + 写锁串行化；raw 追加、clean upsert；`Storage` 协议可换 PostgreSQL；多进程不在 MVP 范围 |
| 怎么扩展到分布式？ | Scheduler 换持久化队列（ack / 重试 / 幂等 task_id）；Binding 换数据库唯一约束 + 租约 TTL；Storage 换 Postgres/对象存储；Metrics 换 OTel/Prometheus；引擎、路由、治理契约不变 |
| 签名顺序问题怎么解决？ | `canonical_url` 排序 query、排除 auth 参数和 fragment；签名器与 mock 服务端共用同一实现；测试覆盖参数顺序无关、URL 篡改、时间过期、identity 交换 |
| raw 为什么存 engine？ | 双引擎下需要知道每条数据来自哪条路径，用于统计兜底比例、排查差异；旧库用前向迁移补列 |
| 任务重试和 HTTP 重试什么关系？ | 目前只有 HTTP 层内部重试（429/5xx/网络），调度器不自动重试整个任务；`u1002` 的 `attempts=1`、`fetch.retries=2` 就是证明；任务级重试要考虑幂等与成本，公开仓未实现 |
| 每次启动 Chromium 会不会太慢？ | 会。MVP 为线程安全与无泄漏选择每请求独立启动/关闭，代价约 2s/次；因此浏览器只用于显式信号，生产应改为共享浏览器 + 上下文池/专用 worker，并补齐内存与启动指标 |
| 基准数字能代表生产吗？ | 不能。回环、单进程、模拟 50ms 浏览器启动、单次运行；它只用于比较仓库内部设计选择。真实 Chromium 的 Canvas demo 只做单次本机成本量级参考。生产压测要分机、真实 RTT/TLS、真实浏览器、多轮取中位数，并测内存/CPU |

---

## 6. 不要过度承诺

- 不说"能绕过某站点 / 某厂商风控"，只说工程架构、路由、降级、并发、治理与可观测性；公开仓里的真实 Chromium 是普通 headless 浏览器，不含隐身、反检测、验证码求解或真实站点知识。
- 私有项目里尚未打通的能力（例如某些站点更新后的签名参数）不要声称已经解决；可以讲你如何定位、验证和划边界。
- 不引用不可复现的数字；公开数字必须带上"回环 mock、模拟启动"的口径，真实 Chromium 单次 demo 运行时间只能作为量级参考并说明环境与并发。私有项目的 benchmark / self-check 原始输出留在私有仓，面试时按记录引用。
- 十三层里标注为"未包含"或"模拟"的层主动说明，不模糊处理；特别说明 `PlaywrightChromiumBackend` 只验证了本地 mock 的 Canvas 场景，不代表能直接采集任意真实站点。

---

## 7. 面试前 5 分钟检查

- [ ] `python -m demo.run_demo` 可运行：记住 6 succeeded / 1 failed、raw 7 / clean 6、http 成功 5 / challenge 2 / 兜底 2。
- [ ] 知道模拟后端 `--with-canvas` 下 `u1007` 失败（raw 7 / clean 6，browser_required 1），以及真实 Chromium 下 `u1007` 成功（7 succeeded / 1 failed、raw 8 / clean 7、browser_required 1、兜底 3）。
- [ ] `python -m unittest discover -s tests -t .` 通过（共 106 个；未安装 Playwright/浏览器时输出 `Ran 103 tests ... OK (skipped=1)`——3 个真实 Chromium 用例同属一类，整体跳过；本机已用 Chrome 验证 `Ran 106 tests ... OK`）。
- [ ] 能解释 `engine.fallback.used`、`engine.http.browser_required` 与双引擎基准的结论。
- [ ] 能讲清 Canvas 场景为什么必须用浏览器、`ready_expression` / `result_expression` 钩子的作用，以及每次启动 Chromium 的成本取舍。
- [ ] 能讲清 cp936 故事的字节、默认编码、reader 线程、临时绕过和永久修复。
- [ ] 能画出双引擎 + 十三层简图，并说明公开 / 私有边界。
