# atlas

> 桌面多角色 Agent 平台 — **MVP 阶段**(当前仅实现 **coding(编程 + 架构 + DevOps)** 一个角色)

## 这是什么

**atlas** 是一个**面向开发者的桌面 Agent 应用**，目标是把"日常编程 + 架构设计 + DevOps"三件事整合到一个具备记忆、工具、长流程协作能力的助手里。

技术上它是「桌面多角色 Agent 平台方案」的 MVP 落地——平台具备**角色子系统**（每个角色 = 独立的工具白名单 + system prompt + workspace），但 MVP 阶段只装一个 `coding` 角色，骨架为未来添加其他角色（如庄园管理、电商、医学研究等）预留。

详细方案：[docs/桌面多角色 Agent 平台方案.md](docs/桌面多角色%20Agent%20平台方案.md)

## 与 gena 的关系

本仓库从 [gena](file:///E:/AIAgent/gena)（同目录平级）fork 而来（初始 commit 对应 gena @77dba2c）。

两者**独立维护、互不引用**：

| | gena | atlas |
|---|---|---|
| 定位 | 可扩展 Coding Agent 的**参考实现**（单进程 REPL） | 桌面多角色 Agent **产品** |
| 角色子系统 | 无（单一工具表） | ✅ `core/role_registry.py` + `roles/` |
| 桌面壳 | 无（仅 REPL） | ✅ PyWebView + FastAPI（MVP Week 2 起） |
| 打包 | 无 | ✅ PyInstaller `.exe`（`scripts/build.py`） |
| LLM 内核 / 工具 / 钩子 | 完整 | **继承** gena 全部 |

> **gena 的 bug fix 不会自动回流到 atlas**——需要手工 `git -C ../gena format-patch <commit> --stdout \| git am`。

## 快速上手

### 1. 安装

需要 Python 3.10+（已在 3.12 验证）。

```bash
cd E:/AIAgent/atlas
pip install -r requirements.txt
# 含测试 + 打包工具：
pip install -r requirements-dev.txt
```

### 2. 配置

```bash
cp config/.env.example config/.env
# 编辑 config/.env，至少填入 ANTHROPIC_AUTH_TOKEN
```

关键环境变量（详见 [CLAUDE.md](CLAUDE.md) 「配置」节）：

- `ANTHROPIC_AUTH_TOKEN` — **必填**
- `ANTHROPIC_BASE_URL` — 网关地址（默认 `https://cngpt.net`）
- `MODEL_NAME` — 模型名（默认 `gpt-5.4`，注意是网关定义的名称，不是真正 Anthropic 模型 ID）

### 3. 启动

**开发模式（REPL，MVP Week 1 阶段唯一可用形态）**：

```bash
python main.py
```

REPL 内置斜杠命令：`/tasks` / `/team` / `/inbox` / `/compact` / `/schedule` / `/role` / `/help`。

**桌面模式（Phase MVP Week 2 起）**：

```bash
python -m atlas.desktop
# 或打包后直接双击 dist/atlas/atlas.exe
```

### 4. 打包为 .exe

```bash
python scripts/build.py
# 产出 dist/atlas/atlas.exe（约 60-80 MB，--onedir 模式）
```

打包不需要用户机器安装 Python——PyInstaller 把 Python 解释器与所有依赖一起打进产物。

## 项目结构

```
atlas/
├── agents/              # Agent 循环（main_agent.py / subagent.py）
├── config/              # 全局配置（settings.py / .env）
├── core/                # LLM 客户端、角色注册表（Week 1 加 role_registry.py）
├── managers/            # 任务、队友、消息总线、钩子、技能、调度器等
├── tools/               # 工具实现（base / git ×17 / ssh ×9 / 任务 / 队友 / ...）
├── utils/               # 路径安全、编码、压缩、循环防护
├── roles/               # 角色定义（YAML）
│   └── coding/          # MVP 唯一角色
│       ├── role.yml     # 角色配置（白名单 + system_prompt + LLM 覆盖）
│       └── templates.yml # 空状态快捷模板卡
├── docs/                # 方案与设计文档
│   ├── 桌面多角色 Agent 平台方案.md     # 整体蓝图
│   ├── 钩子机制方案.md
│   ├── 周期任务方案.md
│   ├── Git 工具支持方案.md
│   ├── SSH 远程主机支持方案.md
│   └── ...
├── hooks/               # 钩子脚本示例
├── skills/              # 按需加载的技能文档
├── tests/               # pytest 套件（继承自 gena）
├── scripts/
│   └── build.py         # PyInstaller 打包脚本
├── main.py              # REPL 入口
├── CLAUDE.md            # Claude Code 的项目指南（架构关键点 + 写代码约定）
├── pyproject.toml
├── requirements.txt
└── requirements-dev.txt
```

## 核心架构

详见 [CLAUDE.md](CLAUDE.md) 「架构关键点」节。简述如下：

1. **LLM 客户端**（`core/llm_client.py`）：Anthropic Messages 协议，含 SSE 流式解析、UTF-8 强制解码
2. **Agent 主循环**（`agents/main_agent.py`）：四道闸门（硬上限 / 预算 / 重复检测 / 无进展检测），全部触发即注入 `<loop-guard>` 强制收尾
3. **角色子系统**（`core/role_registry.py`，**atlas 新增**）：加载 `roles/<name>/role.yml`，把 RoleProfile 注入 ToolDispatcher 实现工具白名单过滤
4. **工具分发**（`tools/tool_dispatcher.py`）：统一注册 + handler 字典；`get_handler` 与 `get_tools` 必须同步维护
5. **钩子机制**（`managers/hook_manager.py`）：11 个生命周期事件 + 退出码协议（详见 docs/钩子机制方案.md）
6. **持久化**：`.tasks/` 任务、`.team/` 队友、`.transcripts/` 历史快照、`.schedules/` 周期任务

## 开发指南

### 跑测试

```bash
pytest tests/
```

### 加新工具

1. 在 `tools/` 下实现 handler
2. 在 `tools/tool_dispatcher.py` 的 `get_handler` 与 `get_tools` 同时注册
3. 决定是否同步到 `agents/subagent.py` 与 `managers/teammate_manager.py`（子 agent 和队友有独立工具表）
4. **更新 `roles/coding/role.yml` 的工具白名单**（即便注册了，角色看不到也没用）
5. 优先返回 `ToolResult`，不要裸 string

### 加新角色（Phase C 起）

1. 在 `roles/<name>/` 下加 `role.yml` + `templates.yml`
2. 重启 atlas，新角色自动出现在左侧栏分组

## 路线图

详见 [docs/桌面多角色 Agent 平台方案.md §12](docs/桌面多角色%20Agent%20平台方案.md)：

- **MVP Week 1**：角色子系统骨架（RoleProfile / RoleRegistry / ToolDispatcher 角色化）
- **MVP Week 2**：PyWebView + FastAPI 桌面壳骨架
- **MVP Week 3**：完整对话 UI（模板卡 / 模型选择 / 工作目录选择 / 自动化入口）
- **MVP Week 4**：任务面板 + 自动化页 + PyInstaller 打包
- **Phase B**：Svelte 前端 + 完整自动化 UI + skill 管理 UI + macOS 打包
- **Phase C**：第二个角色落地，验证多角色框架
- **Phase D**：其他角色、提权机制、云同步

## 许可

MIT
