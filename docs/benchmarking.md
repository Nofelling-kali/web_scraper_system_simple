# 基准测试说明

所有数字都来自 **本仓库、本机回环（127.0.0.1）**。它们用来比较本仓库内部的设计选择（快路径 vs 兜底、池化 vs 每次新建、并发级别），**不能**当作生产站点或真实 Chromium 的性能结论。真实 Chromium 后端仅用于功能演示，未纳入此基准表。

---

## 1. 怎么跑

```powershell
python -m benchmarks.bench --requests 500
```

常用参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--requests` | 300 | 每一行的请求数 |
| `--concurrency` | `1,4,8` | 并发级别列表 |
| `--protected-every` | 4 | 双引擎模式下每 N 个请求打一个受保护用户（`u1004`） |
| `--skip-micro` | 关 | 跳过 CPU 微基准 |
| `--skip-dual` | 关 | 跳过双引擎行 |
| `--json` | 关 | 输出 JSON |

脚本启动本地 mock 站点（端口 0，绑定 127.0.0.1），预热 10 次 `/health` 后依次测量：

- **pooled**：所有请求共享一个 `FetchClient`（共享 `MockSigner`、`TokenBucket`、`UrllibTransport`）。
- **cold**：每个请求新建 `FetchClient` + `MockSigner` + `UrllibTransport`（新的 urllib opener）。
- **dual(1/4)**：共享 `DualEngineRouter`；每 4 个请求有 1 个打受保护用户 `u1004`。快路径收到 403 challenge 后兜底到 `SimulatedBrowserBackend`，它每次模拟 50ms 启动延迟。该脚本不使用 `PlaywrightChromiumBackend`，也不测真实 Chromium 启动开销。

---

## 2. 测试环境

- 操作系统：Windows 开发机（PowerShell）
- Python：3.11.5
- 机器：单机，客户端与 mock 服务端在同一进程内（不同线程）
- 网络：回环 `127.0.0.1`
- 每行 500 个请求，代表性单次运行

---

## 3. 原始输出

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

---

## 4. 结果解读

### 4.1 CPU 微基准：签名不是瓶颈

`canonical_url` 约 10.5 万次/秒，`mock_signature`（HMAC-SHA256 + 规范化）约 7.8 万次/秒。即使把签名耗时全部算进去，也远小于一次 HTTP 往返（回环 p50 约 1ms，真实网络通常更高）。这支持了架构选择：**把签名放在进程内快路径，瓶颈留给网络与并发，而不是每个请求起浏览器。** 真实生产签名器可能贵得多，但那是私有适配器的实现细节；`Signer` 接口允许替换。

### 4.2 池化 vs 每次新建

- 并发 1：pooled 328.1 req/s vs cold 148.7 req/s（约 2.2×）。差距来自每个请求都重新构造 `MockSigner`、`TokenBucket` 和 `urllib` opener。
- 并发 4：1282.6 vs 827.6 req/s（约 1.55×）；并发 8：1253.8 vs 801.1 req/s（约 1.56×）。
- 纯 Python + 标准库下，"冷启动"本身不贵，所以差距有限；**池化的价值随初始化成本放大**。在生产血缘的 Node worker / JSDOM / 浏览器场景里，每次冷启动要创建 JS 环境或浏览器上下文，池化是数量级差异；这里用 `cold` 行演示同一测量方法。
- **倍数不是常数**：并发 4/8 的 pooled 领先较稳定，而并发 1 的绝对吞吐和倍率会被主机瞬时噪声显著扰动（见 §5）；在同一台机器上重复运行，pooled 仍不低于 cold，但差距可能收窄到约 1.1–1.6×。因此看趋势而不是背单个数字。

### 4.3 并发上限

pooled 从并发 1（328.1 req/s）提升到并发 4（1282.6 req/s），再增加到并发 8 反而略降（1253.8 req/s）。原因：

- 客户端与 mock 服务端共享同一个 Python 进程，受 GIL 约束；
- `ThreadingHTTPServer` 每连接一个线程，`urllib` 每请求新建连接；
- 回环延迟很低，线程调度与连接建立开销占比变大。

这**不是**生产环境的天花板，只是这个单进程 mock 的测量边界。生产压测应把服务端与客户端分机，并使用连接池客户端。

### 4.4 双引擎：兜底率是成本驱动器

`dual(1/4)` 中每 4 个请求有 1 个触发兜底（500 个请求 → 125 次 fallback），每次兜底模拟 50ms 启动：

- 并发 1：35.2 req/s；p50 15.08ms，p95 96.41ms。25% 的慢请求把整体吞吐拉到约 1/9（按本次运行的同模式单请求水平估算）。
- 并发 4：193.7 req/s；p95 77.37ms。
- 并发 8：395.6 req/s；p95 74.37ms。并发可以隐藏部分兜底延迟，但 p95 仍在 74ms 以上，因为每次兜底本身就要 50ms+。
- 结论：**优化兜底路径的启动成本、降低兜底率，比单纯调大并发更重要。** 对应到架构上就是：
  1. 只在显式浏览器信号（`ChallengeRequired` / `BrowserRequired` / target `requires_browser`）时兜底（ADR-002）；
  2. 用熔断器在连续挑战时跳过快路径（ADR-003）；
  3. 把 `engine.fallback.used / tasks.submitted` 作为核心监控指标。

### 4.5 一个压测插曲：先排除测试工具的伪影

最初用 300 请求跑基准时，出现了一个"违反直觉"的结果：pooled 并发 4 是 1240 req/s，并发 8 反而只有 573 req/s，`max` 高达 513ms。第一反应是 GIL 或客户端线程不够，但 500ms 量级的毛刺不像普通的调度抖动。

排查后发现是标准库 `ThreadingHTTPServer` 的默认 `request_queue_size = 5`（`listen()` backlog 只有 5）——并发 8 时连接在监听队列里溢出，触发 SYN 重传等待。把 mock 服务端改成 `MockHTTPServer` 并设置 `request_queue_size = 128` 后，并发 8 恢复到约 1200–1250 req/s，`max` 降到 20ms 左右。同时给 mock handler 开启 `disable_nagle_algorithm = True`（`TCP_NODELAY`），避免 headers 与 body 分两次写入时触发 Nagle / 延迟 ACK 伪影。

这条经验写进文档，是因为它比数字本身更有价值：**看到反常数据时，先怀疑测量工具和测试环境，再改业务代码。**

---

## 5. 有效性与局限

1. **回环、单进程**：没有真实网络 RTT、TLS 握手、DNS、拥塞控制；客户端和服务端争抢同一个 GIL。
2. **模拟浏览器**：`SimulatedBrowserBackend` 的 50ms 是人为设定的启动延迟，不代表 Chromium/Playwright 的启动时间、内存或稳定性。`PlaywrightChromiumBackend` 的功能演示（`--with-canvas`）在单次本机运行中每次兜底约 2s，这同样只是提示成本量级：它每请求启动全新 headless Chromium，受机器、浏览器版本和并发影响，不是基准结果。生产评估必须单独测真实浏览器的启动、内存、CPU 与上下文池化收益。
3. **单次运行、主机噪声**：500 请求/行，p95 基于约 25 个慢样本；单次运行会受主机调度、后台进程和安全扫描影响。我们在同一台机器上观察到并发 1 的 p50 在约 1ms 与约 15ms 之间跳变，吞吐可相差数倍；并发 4/8 与 dual 的相对趋势更稳定。因此表中的数字是"代表性单次运行"，不是硬件保证值；写进简历或面试材料时，建议多跑几次取中位数，并保留原始输出。
4. **mock 站点行为**：受保护用户只有 `u1004` / `u1006`，`dual` 模式固定打 `u1004`；`u1007` 是 HTML/Canvas 壳场景，不在 `dual` 基准里。生产站点的 challenge / HTML 壳分布、Canvas 比例、重试比例、限流策略都不同。
5. **没有测量内存**：当前脚本只测吞吐和延迟；生产评估还需要 RSS / CPU / 文件描述符 / 线程数。
6. **没有真实签名器**：`MockSigner` 只做 HMAC；生产签名器的 CPU 成本取决于具体实现，需单独压测后再决定签名进程池大小。

---

## 6. 如果要在生产环境测什么

| 维度 | 建议指标 / 方法 |
|---|---|
| 端到端延迟 | 分位数 p50 / p95 / p99，按引擎（http / browser）拆分 |
| 吞吐 | 按并发梯度测 req/s，找到拐点；区分任务级与请求级 |
| 兜底率 | `engine.fallback.used / tasks.submitted`，按站点/时段拆分 |
| 成功率 | 任务成功率、重试次数分布、失败原因分类 |
| 资源 | 每 worker RSS、CPU、线程数、连接数、队列深度 |
| 稳定性 | 30–60 分钟持续压测，观察内存泄漏、队列堆积、熔断次数 |
| 限流影响 | 不同 `rate_per_second` 下的吞吐与 429 比例 |
| 冷启动 | 空池到稳定吞吐的爬坡时间（生产血缘里对应 worker / 浏览器上下文启动） |

复现命令：

```powershell
python -m benchmarks.bench --requests 500
python -m benchmarks.bench --requests 500 --json
```
