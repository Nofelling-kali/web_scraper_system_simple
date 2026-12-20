# 安全、脱敏与合规边界

## 1. 定位

本仓库是**公开的作品集 / 面试展示 MVP**：

- 只访问 `127.0.0.1` 上的本地 mock 站点；
- 只使用合成数据（`Alice`、`Bob` 等虚构 profile）；
- 不包含任何真实站点适配器、生产签名 SDK、代理、账号、Cookie、会话或站点知识库；
- 不是开箱即用的第三方站点采集或绕过工具。

公开仓展示的是工程骨架：双引擎路由与降级、失败语义、身份一致性、并发与背压、数据治理、存储迁移、可观测性、测试与基准。

---

## 2. 公开仓明确不包含的内容

| 资产 | 处理方式 | 公开仓替代 |
|---|---|---|
| 生产签名 SDK / WASM / 浏览器端签名脚本 | 不发布 | `Signer` 协议 + `MockSigner`（仅 HMAC-SHA256 演示） |
| TLS / JA3 / JA4 指纹模板、自定义 TLS 栈 | 不发布 | `Transport` 协议 + 标准库 `UrllibTransport` |
| 反检测补丁、CDP 注入、隐身脚本、指纹伪造、真实浏览器 Profile | 不发布 | `BrowserBackend` 协议 + `SimulatedBrowserBackend`（默认）+ 可选 `PlaywrightChromiumBackend`（普通 headless Chromium，无隐身/反检测） |
| 验证码模型、视觉求解器、打码平台接入 | 不发布 | mock 站点的 `/browser/session` 挑战流程（仅演示） |
| 站点知识库、选择器、逆向记录、检查清单 | 不发布 | 无；文档只描述通用工程模式 |
| 真实代理 IP、账号密码、隧道、跳板机、内网主机 | 不发布 | 合成身份；代理 URL 为 `127.0.0.1:190xx` 占位且不会被拨号 |
| 真实账号 Cookie、Token、会话文件 | 不发布 | 无；`.gitignore` 排除 `session/`、`profiles/`、`.env` |
| 真实站点数据、抓包、日志 | 不发布 | `demo/mock_server.py` 内的合成 profile |
| 浏览器二进制、`node_modules`、SDK bundle、模型权重 | 不发布 | 零运行时依赖；`.gitignore` 排除构建与运行时产物 |

> 判断标准：**可以公开"我做了什么工程"，不公开"具体怎么绕过某个站点"。**

---

## 3. 公开仓内的安全默认值

- `demo/mock_server.py` 默认只绑定 `127.0.0.1`，端口为 0（系统分配），测试与 demo 结束后立即关闭。
- `UrllibTransport` 使用 `urllib.request.ProxyHandler({})` 构造 opener，**故意忽略环境变量代理**，避免 demo 误经开发者本机代理访问外部。
- `MockSigner` 的密钥只用于本地演示（默认 `demo-secret-change-me`），不是安全凭据；`SECURITY.md` 明确说明不可复用。
- 公开代码没有 `eval` / `exec` / 动态代码执行，没有对第三方域名的请求；`PlaywrightChromiumBackend` 只由 Demo 传入 `127.0.0.1` 的签名 URL，并等待本地 mock 页面的就绪/结果钩子。
- Playwright 是可选 extra，仓库不携带浏览器二进制；`python -m playwright install chromium` 下载的浏览器位于用户本机缓存，不进入仓库。后端只启动普通 headless Chromium，不注入 stealth patch、不伪造指纹、不求解验证码。
- 真实 Chromium 集成测试在缺少 Playwright 或可启动浏览器时自动跳过；默认 Demo 与 CI 不需要任何第三方依赖。
- 测试全部在临时目录或内存中运行；生成的 `data/`、`*.db`、`*.jsonl` 已加入 `.gitignore`。
- `SECURITY.md` 提供私密漏洞报告渠道，并提醒不要在报告中附带真实凭据或个人数据。

---

## 4. 首次 push 前的检查清单

- [ ] 确认 `git status` 只包含预期源码、测试和文档，没有 `data/`、`.env`、数据库、日志、`__pycache__`。
- [ ] 用 `gitleaks` / `trufflehog` 等工具扫描一遍提交内容与 Git 历史。
- [ ] 全局搜索真实代理 IP、内网域名、主机名、账号、Cookie、Token、私钥、本机绝对路径。
- [ ] 确认没有把私有完整项目目录直接 `git init` 后推到公开远端。
- [ ] 确认 README / docs 不包含厂商绕过细节、真实站点名称相关的攻击步骤或未验证的生产数字。
- [ ] 运行 `python -m unittest discover -s tests -t .`、`python -m demo.run_demo`、`python -m benchmarks.bench` 全部通过（真实 Chromium 集成用例在缺少 Playwright/浏览器时应跳过）。
- [ ] 如修改了真实浏览器路径，额外运行 `python -m demo.run_demo --browser-backend playwright --with-canvas --db data/canvas-demo.db`（可用 `--browser-channel chrome`），确认只访问 `127.0.0.1` 且未新增站点选择器、隐身脚本或凭据。
- [ ] 如需引用私有项目的 benchmark / self-check 结果，先确认原始输出可查，并在私有仓保留记录；公开仓只声称可复现的数字。

---

## 5. 负责任使用

如果你基于本仓库扩展真实适配器，请自行确保：

1. 遵守目标站点的服务条款、`robots.txt` 以及适用法律法规；
2. 只采集你有权访问的数据，不绕过登录、付费墙或访问控制；
3. 对个人信息执行最小化采集、访问控制、保留期限与审计；
4. 在获得授权或使用自有测试环境的前提下做压力测试；
5. 不把公开仓当作"免审查"的挡箭牌：本仓库的 `TokenBucket`、重试与身份绑定是工程演示，不是对任何站点政策的豁免。

---

## 6. 私有仓与公开仓的分离建议

- 公开仓：`web_scraper_system_simple`（本目录），独立 Git 仓库，只有脱敏后的 MVP。
- 私有仓：完整项目，保持独立；不要把公开仓作为 remote 加到私有仓，也不要反过来。
- 从私有仓向公开仓移植代码时，逐文件审查：去掉站点名、SDK、真实配置、日志、测试夹具中的真实数据。
- 如果私有仓将来要开源，先做一次完整历史清理（重写历史或只导出干净快照），因为从 Git 历史中删除文件并不等于从历史提交中删除。
