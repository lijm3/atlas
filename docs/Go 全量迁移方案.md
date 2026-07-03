# atlas Go 全量迁移方案

> 状态：草案 v1（2026-06-01）
> 作者：Claude（应用户要求出具）
> 关联：[桌面多角色 Agent 平台方案](桌面多角色%20Agent%20平台方案.md)、[钩子机制方案](钩子机制方案.md)、[Git 工具支持方案](Git%20工具支持方案.md)、[SSH 远程主机支持方案](SSH%20远程主机支持方案.md)

---

## 0. 前提与诚实记录（必读）

本方案应用户明确要求"把整个项目改成 Go"而出。出具前必须把一个事实写在最前面，避免日后误判动机：

- **闪退问题在 2026-06-01 已经定位真凶并根治、验证通过**（见记忆 `exe-startup-hardening.md` 根因 5）。真凶是本机 PATH 上 `mysql-8.0.34-winx64/bin` 带的旧版 `libcrypto-3-x64.dll`(OpenSSL 3.0.9) 按 Windows DLL 搜索顺序顶替了 frozen 配套的 `_ssl.pyd`(需 3.0.13)，OpenSSL 调 `ExitProcess` 自杀。已用 `scripts/rt_dll_priority.py` 的 `SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)` 把整条 PATH 从 DLL 搜索链摘掉根治。
- **因此，本次重写的正当动机不是"修闪退"**（那已修好，一行代码的量级），而是用户主动选择的更长远收益：**单文件分发、从根上消灭 Python frozen 的 DLL/打包脆弱性、启动更快、内存更低、并发模型更自然**。

> ⚠️ 全篇最重要的一条技术红线：**Go 版必须做到零 cgo（`CGO_ENABLED=0`）静态编译。** 一旦任何依赖引入 cgo（典型如 `mattn/go-sqlite3`、某些 TLS/SSH 绑定），就又把"依赖系统/外部 DLL"的老问题搬回来了——那等于白重写。下文所有选型都以"纯 Go、可静态编译进单个 exe"为硬约束。Go 标准库的 `crypto/tls` 是**纯 Go 实现**，根本不碰 `libcrypto`/`_ssl`，这才是"从根上免疫上次那类闪退"的真正所在。

---

## 1. 现状盘点（迁移基线）

源码规模（不含 build/dist/.git）：**61 个 Python 文件，约 10300 行** + 前端 8 个 Svelte/TS 文件。

| 子包 | 行数 | 职责 | 迁移风险 |
|---|---|---|---|
| `config` | 133 | 环境变量配置 | 低 |
| `core` | 500 | LLM 客户端（含手写 SSE 解析）+ 角色注册表 | **高**（SSE）|
| `tools` | 1128 | base/git(17)/ssh(9) + 分发器 | 中 |
| `managers` | 1653 | 队友线程/钩子(11 事件)/任务/消息总线/后台/技能/todo/shutdown | **高**（并发模型）|
| `agents` | 1099 | 主循环 + subagent + 四道循环闸门接线 | **高** |
| `utils` | 1267 | 压缩/循环防护算法/路径/编码/SSH client/日志 | 中（循环防护是纯算法，可对拍）|
| `atlas` | 1106 | 桌面壳（PyWebView+FastAPI）+ API 路由 | **高**（生态差距）|
| `roles` | YAML | coding 角色定义 + 模板 | 低（embed）|
| `frontend` | Svelte 5 | UI | **零改动**（构建产物 embed）|

外部依赖：`requests` / `python-dotenv` / `PyYAML` / `paramiko` / `pywebview` / `fastapi` / `uvicorn`。

---

## 2. 技术选型映射表（Python → Go）

| Python | 用途 | Go 选型 | cgo? | 备注 |
|---|---|---|---|---|
| `requests` | HTTP | 标准库 `net/http` | 否 | SSE 用 `bufio.Reader` 手解析，比 Python 更干净 |
| 手写 SSE 解析 | Anthropic 流式 | `net/http` + `bufio.Scanner`/`Reader` | 否 | 见 §5.1，**核心难点** |
| TLS（隐式经 `_ssl`）| HTTPS | 标准库 `crypto/tls` | **否（纯 Go）** | **本次重写的"防闪退"内核**——不再有 libcrypto DLL |
| `python-dotenv` | .env | `github.com/joho/godotenv` | 否 | |
| `PyYAML` | role.yml | `gopkg.in/yaml.v3` | 否 | |
| `paramiko` | SSH/SFTP | `golang.org/x/crypto/ssh` + `github.com/pkg/sftp` | 否 | 纯 Go，完美替代 |
| SQLite（`.gena.db`）| 任务/消息持久化 | **`modernc.org/sqlite`** | **否（纯 Go）** | ⚠️ **不要用 `mattn/go-sqlite3`（cgo）**；或改用纯 Go KV（`bbolt`）见 §4.5 |
| `fastapi` + `uvicorn` | 本地 HTTP/SSE 后端 | 标准库 `net/http` 或 `chi` | 否 | SSE 用 `http.Flusher` |
| `pywebview` | 桌面壳 | **`wails v2`**（Windows 走 `go-webview2` 纯 Go）| 否（Win）| 见 §5.2，**最大不确定性** |
| `subprocess`（hooks/git/bash）| 进程调用 | 标准库 `os/exec` | 否 | |
| `threading.Thread`（teammate）| 并发 | `goroutine` + `channel` | 否 | 并发模型重构，见 §4.7 |
| `hashlib.md5` / `json` | 指纹 | `crypto/md5` / `encoding/json` | 否 | JSON 需注意有序键（见 §5.3）|
| `logging` | 日志 | 标准库 `log/slog` | 否 | |
| Anthropic 官方 SDK | （备选）| `anthropic-sdk-go` | 否 | **不推荐**：本项目面向非标准第三方网关，自写更可控（见 §5.1）|

**结论：除桌面壳外，全链路都有成熟的纯 Go 替代，`CGO_ENABLED=0` 完全可行。**

---

## 3. 目标项目布局（标准 Go layout）

```
atlas-go/
├── go.mod
├── cmd/
│   ├── atlas-repl/       main.go      # 对标 main.py（CLI REPL，第一个里程碑）
│   └── atlas-desktop/    main.go      # 对标 atlas/desktop.py（桌面壳，最后里程碑）
├── internal/
│   ├── config/           settings.go  # 环境变量 + .env
│   ├── llm/              client.go sse.go   # §4.2 LLM 客户端 + SSE
│   ├── loopctl/          detector.go progress.go budget.go result.go  # §4.3 四道闸门（纯算法）
│   ├── tools/            dispatcher.go base.go git.go ssh.go  # §4.4 工具注册表
│   ├── agent/            main_agent.go subagent.go  # §4.6 主循环
│   ├── managers/         task.go bus.go background.go teammate.go hook.go skill.go todo.go
│   ├── role/             registry.go profile.go     # §4.9 角色子系统
│   ├── store/            sqlite.go     # §4.5 持久化
│   └── server/           app.go session.go sse.go routes.go  # §4.10 HTTP/SSE 后端
├── roles/                coding/role.yml templates.yml   # //go:embed
├── frontend/             # 原样搬运 Svelte 工程；构建产物经 //go:embed 进二进制
└── web/embed.go          //go:embed frontend/dist
```

> 与 Python 版的对应：`internal/<pkg>` ≈ 原 `<pkg>/`。Go 的 `internal/` 防止外部 import，契合本项目"单体应用"定位。

---

## 4. 模块迁移详解（按依赖与风险排序）

### 4.1 config（先行，低风险）

`internal/config`：`godotenv.Load()` 复刻 `_load_env_files` 的"cwd → exe 同目录"两段加载（frozen 概念在 Go 里消失，统一用 `os.Executable()` 求 exe 目录）。所有 `MAX_*`/`TOKEN_*`/`LLM_*` 用 `os.Getenv` + 默认值的 `getEnvInt/getEnvBool` 辅助函数。

> 收益：Go 单二进制天然没有 `sys.frozen` / `_MEIPASS` / DLL 搜索路径这些概念，§0 红线提到的整套 frozen 兜底（`rt_dll_priority.py`、`_resource_root` 回退、faulthandler crash log）**全部可以删除**——这是重写换来的最大"复杂度净减少"。

### 4.2 LLM 客户端 + SSE（核心，高风险）

对标 `core/llm_client.py`。要 1:1 保住的契约：

1. **双 auth header**：`Authorization: Bearer <token>` **同时** `x-api-key: <token>` + `anthropic-version: 2023-06-01`。
2. **请求体**：`model/messages/max_tokens/stream` + 可选 `system`/`tools`。
3. **流式与非流式返回结构等价**：都产出含 `content[]` + `stop_reason` 的结构体。
4. **SSE 累积语义**（见 §5.1）：按 `content_block_start/_delta/_stop`、`message_delta`、`message_start` 累积；`tool_use` 的 `input_json_delta` 分片在 `content_block_stop` 合并 `json.Unmarshal`。
5. **`text_delta_cb` 回调**：Go 里改为 `func(string)` 入参或 channel，把 token 转发给 UI/SSE，回调内 panic 用 `recover` 吞掉。
6. **空 content 重试**：保留 `MAX_EMPTY_RETRIES` 语义。

Go 优势：字符串原生 UTF-8，`_ensure_utf8_response` 这类乱码兜底**可删**。

### 4.3 循环防护（最适合最先写 + 单测对拍）

对标 `utils/loop_control.py`，**纯算法、零 IO、零并发**，是整个迁移里最干净的一块，建议**第一个用 Go 写并与 Python 版逐用例对拍**（同样输入 → 同样的"触发/不触发"判定），把它当作"重写未走样"的标尺。

| 组件 | 算法（必须精确复刻） |
|---|---|
| `LoopDetector` | 入参规范化（丢 `timestamp/ts/time/nonce`、字符串 `strip`）→ `md5(name:json(sorted_keys))[:16]` 指纹 → window=3/threshold=2 计数 + ABAB 交替检测 |
| `ProgressTracker` | 每个结果取前 200 字符 → 按空白分词成集合 → 相邻轮 **Jaccard 相似度** → window=3、均值 ≥0.9 判无进展 |
| `BudgetController` | wall-clock 60s + token 150000 双预算 |
| `ToolResult` | `[DONE \| CHANGED \| NO_CHANGE \| ERROR]` 状态前缀；支持 `content` 为字符串或 content-block 列表（image 透传）|

⚠️ JSON 指纹要和 Python `json.dumps(sort_keys=True, ensure_ascii=False)` 字节级一致，否则 MD5 不同（见 §5.3）。

### 4.4 工具系统（中风险）

Python 的 `ToolDispatcher` 用一个大 `dict[str, lambda]` + role 白名单过滤。Go 改为**接口 + 注册表**：

```go
type Tool interface {
    Name() string
    Schema() ToolSchema          // 对应 get_tools() 的 input_schema
    Run(input map[string]any) loopctl.ToolResult
}
type Dispatcher struct {
    tools map[string]Tool
    role  *role.Profile          // nil = 全开（gena 兼容）
}
func (d *Dispatcher) Handler(name string) Tool   // 含 _is_allowed 白名单判定
func (d *Dispatcher) Tools() []ToolSchema         // 含白名单过滤
```

- `_is_allowed` 的三层规则（core_tools 留空=Tier1 全开 / role_pack / `git_*`·`ssh_*`·`task`·teammate 类别开关）原样移植。
- **`get_handler` 与 `get_tools` 必须同步**这条 CLAUDE.md 约定，在 Go 里用"每个 Tool 同时实现 `Schema()` 和 `Run()`"从结构上消除——schema 和 handler 不再可能漏改其一。
- `compress` 特例（handler 只回字符串、真正动作由主循环捕获）语义保留。
- 工具清单：base 5 + TodoWrite + task + load_skill + compress + background 2 + task_* 4 + teammate 8 + ssh 9 + git 17 ≈ 40 个，逐个搬。

### 4.5 持久化（中风险，选型关键）

现状：已从散文件迁到 **SQLite 单文件 `.gena.db`**，承载 `TaskManager` + `MessageBus`（解决多 teammate 线程并发 race）。

Go 两条路：

- **A（推荐，保真）**：`modernc.org/sqlite`——纯 Go transpile 版 SQLite，`CGO_ENABLED=0` 可用，SQL 与表结构原样搬，行为最贴近现状。
- **B（更轻）**：改用 `go.etcd.io/bbolt`（纯 Go KV）或直接用 goroutine 串行化的内存+JSON 落盘。能去掉 SQL 依赖，但要重写持久层逻辑。

> 建议 A：保持数据模型不变，迁移风险最低；`modernc.org/sqlite` 已是社区主流纯 Go 方案。**坚决避开 `mattn/go-sqlite3`（cgo）**。

### 4.6 Agent 主循环（高风险，集成核心）

对标 `agents/main_agent.py::agent_loop`。**四道闸门 + `_force_conclusion`（注入 `<loop-guard>`、禁用工具、逼出最终答案）语义逐字保留**。`_preprocess` 严格顺序原样复刻：

1. `microcompact`（除最近 3 个外的旧 `tool_result` 置 `[cleared]`）
2. token 估算超 `TOKEN_THRESHOLD` → `auto_compact`（存 transcript JSONL → LLM 摘要）
3. 排空 `BackgroundManager` 通知队列 → `<background-results>` 注入
4. 排空 lead 收件箱 → `<inbox>` 注入

subagent（`agents/subagent.py`）独立工具集（Explore=只读 bash+read_file；general-purpose 加 write/edit）、硬编码 30 轮、无防护——这些差异也照搬。

### 4.7 managers（高风险，并发模型重构）

这是 Go 相对 Python **收益最大**的地方：`threading.Thread(daemon=True)` + 轮询 → `goroutine` + `channel`/`context.Context`。

| Manager | Python | Go |
|---|---|---|
| `TeammateManager` | daemon 线程跑"工作 50 轮 + 空闲轮询"状态机 | 每个 teammate 一个 goroutine；`context.Context` 取代 `shutdown_request` 轮询；身份重注入逻辑保留 |
| `BackgroundManager` | 线程 + 通知队列 | goroutine + buffered channel |
| `MessageBus` | SQLite 收件箱（读后清空）| 同 SQLite，或 channel + 持久化兜底 |
| `HookManager` | subprocess + exit code | `os/exec`（见 §4.8）|

⚠️ Python 那套"跨线程事件投递用 `loop.call_soon_threadsafe`"（桌面壳 SSE）在 Go 里天然简化为 channel，但要用 `context` 做优雅关闭，避免 goroutine 泄漏。

### 4.8 钩子机制（中风险，协议照搬）

11 个事件、subprocess + exit code 0/1/2 协议、按事件分组的 `HOOK_*` 环境变量、30s 超时（SessionEnd 1.5s）——全部用 `os/exec.CommandContext` + `cmd.Env` 复刻。

> Go 的 `exec.CommandContext` 在 Windows 上**能正确杀子进程树**（配合 `os.Process.Kill` + job object），可以顺手修掉 CLAUDE.md 里记的那个"Windows + shell=True 下 timeout 只杀 shell、子 python.exe 成孤儿"的老毛病。

### 4.9 角色子系统（低风险）

`core/role_registry.py` → `internal/role`：`yaml.v3` 解析 `role.yml`。资源用 `//go:embed roles` 打进二进制——**`_resource_root()` 的 `_MEIPASS` 回退彻底消失**（embed 的文件永远在二进制里）。RoleProfile 注入 Dispatcher 的逻辑不变。

### 4.10 桌面壳 + API + 前端（最高不确定性）

| 层 | Python | Go |
|---|---|---|
| 窗口 | PyWebView（主线程）| **Wails v2** 的 `application`/`window`（Windows 走纯 Go `go-webview2`）|
| 后端 | FastAPI + uvicorn 子线程 | `net/http` goroutine（或干脆用 Wails 的 binding 直连，省掉本地 HTTP）|
| 端口/health 轮询 | 随机空闲端口 + `http.client` 绕代理 | Wails binding 模式下**不再需要本地 HTTP/端口/绕代理**；若保留 HTTP 模式则用 `net/http` |
| SSE 事件流 | `/events` + `loop.call_soon_threadsafe` | Wails 的 `EventsEmit` 跨端事件（比 SSE 更原生），或 `http.Flusher` SSE |
| 菜单 | webview.menu | Wails 原生菜单 API |
| 前端 | Svelte 5 + Vite 产物 | **完全不动**，Wails 直接托管 `frontend/dist`（`//go:embed`）|

**两种桌面架构取舍**：

- **架构①「保留 HTTP/SSE」**：Go 端起 `net/http` + SSE，前端几乎零改（仍 `fetch`/`EventSource` 打本地端口）。迁移最快，但保留了"本地端口 + 代理绕过"的复杂度。
- **架构②「Wails binding」**：前端通过 Wails 自动生成的 JS binding 直接调 Go 方法，事件用 `EventsEmit`。更原生、无本地端口、无绕代理，但前端的 `lib/api.ts` 要改造成调 binding（中等改动）。

> 建议先用①快速端到端跑通（前端零改），稳定后再评估是否值得切②。

⚠️ **必须诚实记录的外部依赖**：Wails v2 / 任何 WebView 方案在 Windows 上都依赖系统的 **WebView2 Runtime**（Win11 自带、Win10 多数已随更新预装，缺失时需引导安装或用 Wails 的 bootstrapper）。这不是上次那种"DLL 劫持"问题（不会闪退自杀），但它是一个**仍然存在的外部运行时依赖点**，方案不能假装它不存在。

---

## 5. 关键技术难点与对策

### 5.1 SSE 手解析（最高技术风险）

Python 版踩过的两个坑必须在 Go 复刻防御：

- **多字节字符跨 TCP 包**：Python 走字节流再整体 decode（不用 `decode_unicode=True`）。Go 用 `bufio.Reader.ReadBytes('\n')` 按字节读行，行内容是完整的 UTF-8（SSE 行尾 `\n` 是 ASCII，不会切坏多字节）——Go string 转换天然安全。
- **`tool_use` 入参分片**：`input_json_delta` 的 `partial_json` 片段要 buffer 到 `content_block_stop` 再 `json.Unmarshal`。

**为什么不用官方 `anthropic-sdk-go`**：本项目面向**Anthropic Messages 协议兼容的第三方网关**（`cngpt.net`，`MODEL_NAME=gpt-5.4`），而非真 Anthropic 端点。官方 SDK 对响应结构的假设更严格，且本项目已积累一批"网关怪癖兜底"（空 content 重试、无 charset 强制 UTF-8、`[DONE]` 哨兵）。自写 `net/http` 客户端保留这些兜底、依赖最少、最可控。可把官方 SDK 作为"真 Anthropic 端点"的可选后端备选。

### 5.2 桌面壳生态差距

Python 的 PyWebView 极其顺手；Go 侧 Wails v2 成熟度高但仍有学习曲线 + WebView2 运行时依赖（§4.10）。**这是整个迁移里唯一"可能需要 spike 验证后才能定方案"的部分**，建议 Phase 0 先做一个"Wails 空窗口托管现有 `frontend/dist` 并 binding 一个 echo 方法"的最小验证。

### 5.3 JSON 有序键 / 指纹一致性

`LoopDetector` 指纹依赖 `json.dumps(sort_keys=True)`。Go 的 `encoding/json` Marshal map 时**默认就按键排序**，但要注意：① `ensure_ascii=False` 对应 Go 默认（Go 不转义非 ASCII，但会转义 `<>&`，需用 `Encoder.SetEscapeHTML(false)`）；② 数字/浮点格式化差异。**对拍单测**是唯一保险（§4.3）。

### 5.4 cgo 红线（重申）

编译命令固定 `CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build`。CI 里加一条"确认产物无外部 DLL 依赖"的检查（`dumpbin /dependents` 或 `go version -m`）。这是本次重写"防闪退"承诺能否兑现的唯一硬指标。

### 5.5 行为对拍验收

重写最大的风险是"语义悄悄走样"。对策：在切换前，用同一批输入让 Python 版与 Go 版**并行跑、对比输出**：
- 循环防护：同样的工具调用序列 → 同样的触发判定（可单测）。
- LLM 客户端：同一段 SSE 字节流喂给两版解析器 → 同样的 `content[]`/`stop_reason`（录制真实 SSE 做 fixture）。
- 端到端：同一个 prompt 在两版各跑一遍，人工比对工具调用轨迹。

---

## 6. 分阶段迁移路线图（以"可运行里程碑"为锚）

> 不做"大爆炸"一次性切换。每个 Phase 都有可验证产物；Python 版保持可用直到 Go 版端到端对拍通过。

| Phase | 内容 | 里程碑（验收） | 风险 |
|---|---|---|---|
| **P0 脚手架 + spike** | go.mod、布局、`config`；**Wails 空窗口托管 `frontend/dist` 的最小验证**；`CGO_ENABLED=0` 出一个空 exe 确认无 DLL 依赖 | 空 exe 能跑、Wails 能开窗 | 桌面壳选型证伪点前置 |
| **P1 核心引擎** | `loopctl`（循环防护，**首个写 + 对拍**）+ `llm`（客户端 + SSE，录真实 SSE 做 fixture）| 单测对拍 Python 版通过 | SSE |
| **P2 工具 + 持久化** | `tools`（接口 + 注册表 + base/git/ssh）+ `store`（modernc.org/sqlite）+ `managers/task`·`bus` | 工具单测、SQLite 读写对拍 | JSON 指纹一致性 |
| **P3 CLI 端到端** | `agent`（主循环四闸门 + subagent）+ `cmd/atlas-repl` | **`atlas-repl.exe` 跑通 `/help`→一条真实对话→工具调用→`q`**（对标 main.py 冒烟）| 集成 |
| **P4 并发 managers** | `teammate`（goroutine）+ `background` + `hook`（os/exec 11 事件）+ `skill`/`todo` | 队友自动认领任务、钩子触发可观测 | goroutine 泄漏/优雅关闭 |
| **P5 桌面壳** | `server`（HTTP/SSE 或 Wails binding）+ `cmd/atlas-desktop` + 前端 embed | **`atlas-desktop.exe` 双击出窗口、发消息走通 LLM、SSE 流式 + 工具卡片**（对标桌面壳现状）| WebView2 运行时 |
| **P6 打包 + 验收** | 单 exe 产物、图标、版本信息；§5.5 端到端对拍；灰度替换 | 单文件 exe 通过全部对拍，体积 < Python onedir | — |

**工作量量级（参考，非承诺）**：纯逻辑层（P1–P4）对一位熟悉 Go 的开发者约 3–5 周；桌面壳（P5）因生态差距和 WebView2 联调是最大变量，1–2 周起，可能更久。总体 **4–8 周全职**量级，桌面壳是不确定性主源。

---

## 7. 风险登记册

| # | 风险 | 等级 | 缓解 |
|---|---|---|---|
| R1 | 误引入 cgo 依赖 → 退回 DLL 地狱，重写白做 | **致命** | §5.4 硬约束 + CI 检查产物无 DLL |
| R2 | 桌面壳 Wails 生态不如 PyWebView 顺手 / WebView2 运行时缺失 | 高 | P0 spike 前置证伪；准备 WebView2 bootstrapper |
| R3 | SSE 解析与各网关怪癖不兼容 | 高 | 录真实 SSE 做 fixture 对拍；保留空 content 重试等兜底 |
| R4 | 循环防护语义走样（指纹/相似度）| 中 | 纯算法对拍单测，首个迁移 |
| R5 | 并发重构引入 goroutine 泄漏/死锁 | 中 | `context.Context` 统一取消；`-race` 跑测试 |
| R6 | 重写期 Python 版 bug fix 与 Go 版双线维护 | 中 | 冻结 Python 版功能，只做 P6 前的必要修补 |
| R7 | 行为回归（用户感知差异）| 中 | §5.5 端到端对拍 + 灰度 |

---

## 8. 明确"不重写 / 可删除"清单

**零改动搬运**：
- `frontend/`（Svelte 5 工程）——仅构建产物 embed 方式变化，源码不动（架构①下连 `lib/api.ts` 都不用动）。
- `roles/coding/role.yml`、`templates.yml`、`skills/*` 文档——embed 进二进制。
- `.claude/hooks.json` 协议、钩子脚本——协议不变，Go 侧只换执行器。

**重写后可永久删除（复杂度净减少）**：
- `scripts/rt_dll_priority.py`（DLL 搜索收窄）——Go 无此问题。
- `atlas/desktop.py` 里 faulthandler crash log、`_install_exception_hooks`、`_log_diagnostic_env` OpenSSL 自检——Go `panic/recover` + `log/slog` 取代。
- `config/settings.py::_load_env_files` 的 frozen/`_MEIPASS` 分支、`core/role_registry.py::_resource_root` 回退——embed 后无意义。
- `utils/encoding_utils.py`（Windows 中文 subprocess 兜底）、`_ensure_utf8_response`——Go 原生 UTF-8。
- PyInstaller 整条链路（`atlas.spec`、hiddenimports、runtime_hooks、39MB `_internal/`）。

---

## 9. 待用户拍板的关键决策

1. **桌面壳架构**：①保留 HTTP/SSE（前端零改、最快）还是 ②Wails binding（更原生、无端口）？建议先①后评估②。
2. **持久化**：A `modernc.org/sqlite`（保真）还是 B `bbolt`/JSON（更轻、需重写持久层）？建议 A。
3. **是否要 `cmd/atlas-repl`**：是否仍保留 CLI REPL 入口（对开发/调试有用，且是 P3 的天然里程碑）？建议保留。
4. **目标平台**：仅 Windows，还是顺带 macOS/Linux？（仅 Windows 可让 Wails 走纯 Go 路径，零 cgo 最干净；跨平台会把 cgo 红线复杂化。）
5. **迁移期 Python 版**：冻结功能只修关键 bug，确认？

---

## 附：一句话总结

技术上**完全可行且收益明确**（单文件、零 DLL 脆弱性、并发更优、可删一大堆 frozen 兜底）；唯一真正的不确定性是**桌面壳（Wails + WebView2）**，建议 P0 先 spike 验证。**铁律是全程零 cgo**——这是"用 Go 换来不再闪退"这一承诺能否兑现的唯一硬指标。
