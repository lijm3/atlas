# 桌面多角色 Agent 平台方案

> **目标定位**：把 gena 从单进程 Python REPL 转型为面向 7 个垂直行业的桌面 Agent 平台。核心矛盾是 **工具膨胀 → 提示词膨胀 → 上下文成本与模型注意力衰减**；解法是 **角色化工具加载** + **四层工具组织**。
>
> 本方案是落地手册，不是产品文档。其中若干**重大设计抉择**用 ❓ 标注，建议在动手前先拍板。

> ---
>
> **🎯 atlas 项目作用域声明（2026-05-24）**
>
> 本仓库 **atlas** 是本方案的 MVP 落地，**当前仅实现 coding（编程+架构+DevOps）一个角色**。文档保留完整的"7 行业角色"设计资料，作为未来扩展的参考素材——具体而言：
>
> - **§3 / §7 / §附录 C** 标为"未来扩展参考"，**当前不实现**
> - **§12 分期落地**已按 atlas 项目重写
> - 其余章节（§4-6 / §8-11）是通用框架，coding 角色与未来角色都适用
>
> 起源：本项目从 gena 仓库 fork 而来（初始 commit @gena-77dba2c），gena 仍作为原型保留在 `E:/AIAgent/gena`。

## 0. TL;DR

| 维度 | 决策 |
|---|---|
| 桌面壳 | **PyWebView + 本地 FastAPI + Svelte 前端**（详见 §8，备选 Electron / Tauri） |
| 角色架构 | **RoleProfile** = system_prompt + tool_whitelist + skills + workspace + hooks，YAML 配置可热加载 |
| 工具组织 | **四层**：Core（10）→ Role pack（10–20）→ Skill-on-demand（按需）→ Subagent 委托（窄工具集） |
| 单次 prompt 工具数预算 | **目标 ≤ 25 个工具 / ≤ 8K tokens** 的系统提示 |
| 跨角色协作 | 复用现有 `TeammateManager`：每个 teammate 自带 RoleProfile，可跨角色派生 |
| 持久化 | **per-role workspace**（`workspaces/<role>/`），独立 `.gena.db` / `.tasks` / `.transcripts` |
| MVP | 先做 **1 个角色（推荐：电商 或 庄园管理）**完整跑通，再横向铺其他 6 个 |
| 复用 | hooks / git / ssh / tasks / teammates / skills 全部保留；新增的只有"角色子系统 + 桌面壳" |

## 1. 背景与定位

### 1.1 现状

- gena 是 Python CLI（`python main.py` → REPL），单用户、单工作目录、单工具表
- 当前 `ToolDispatcher` 已经注册了 **~50 个工具**（base / git ×17 / ssh ×9 / 任务×4 / 队友×3 / 后台×3 / 通信×3 / todo / skill / compress 等）
- 一次 LLM 调用的 `tools=[...]` 已经接近 4K tokens；system prompt 加上 skill 描述再 ~2K；**还没真正进入业务领域，提示词预算就用掉 30%+**
- 七个行业各有 10–30 个领域专用工具（CRM / PMS / LMS / ERP / 各种 API / 数据库连接器 等）。若都塞进同一张表 → **系统提示破 30K**，模型对工具的注意力会显著下滑（"工具迷失"现象），且推理成本激增
- 桌面化是次要诉求 —— 真正的复利是 **多角色 + 工具分流**

### 1.2 问题陈述（一句话）

> "如何在保留 gena 现有 agent 内核（loop guard / 钩子 / 队友 / 任务 / git / ssh / 压缩 / 子 agent / skill）的前提下，让 **每个行业角色只看到自己需要的 ~20 个工具**，并把这套能力封装进桌面应用？"

### 1.3 现状里能直接复用的关键能力

| 能力 | 模块 | 角色化时的复用方式 |
|---|---|---|
| 工具分发 | `tools/tool_dispatcher.py` | RoleProfile 指定白名单子集；Dispatcher 改为按角色返回 schema |
| 技能按需加载 | `managers/skill_loader.py` + `skills/` | 已是"按需加载文档"模式，天然适合角色化扩展 |
| 钩子 | `managers/hook_manager.py`（11 事件） | per-role `.hooks.json`，外加全局 hooks |
| 任务 / 队友 / 收件箱 | `managers/task_manager.py` / `teammate_manager.py` / `message_bus.py` | 全部加 `role` 字段隔离 |
| Git 工具 | `tools/git_tools.py`（17 个） | 作为 "开发者支持类" Tier 2 工具，并非所有角色都启用 |
| 循环防护 | `utils/loop_control.py` | 不动 |
| 子 agent | `agents/subagent.py` | 派子 agent 时可指定 role，子 agent 拿对应窄工具表 |

## 2. 目标与非目标

### 2.1 目标

- 7 个角色各自有**独立工具集 + 独立 system prompt + 独立 workspace + 独立钩子配置**
- 桌面应用提供：角色选择、对话窗口、任务/队友/收件箱面板、配置中心
- 一个对话只暴露 **当前角色的工具**；切换角色 = 重建工具表 + 重置/隔离会话
- 兼容现有 CLI 入口（`python main.py` 仍可跑，作为开发模式）
- 每角色提示词预算可量化：`系统提示 + 工具 schema ≤ 8K tokens`
- 安全栏（hooks / safe_path / git 白名单 / ssh allowed_prefix）**全部继承**

### 2.2 非目标

- 不实现多用户 / 多终端 SaaS —— 桌面单用户为主，未来再加云端同步
- 不替换 LLM 协议层（仍走 Anthropic Messages 兼容网关）
- 不做"完全在线协作"——多角色协作仍是单机进程内 teammate
- 不做插件市场 —— RoleProfile 是文件配置，足以满足"用户自己加角色"
- 不做语音 / 视频 / 实时摄像头输入 —— 文本 + 图片够用（图片支持已有）
- **不做** "所有角色共享同一工具表 + 让模型自己判断该用哪个" —— 这正是本方案要解决的反模式

## 3. 七大角色场景速览（未来扩展参考，atlas 当前不实现）

详细工具包见 §7，这里给一句话定位 + 关键场景。

| 角色 | 一句话定位 | 关键场景 |
|---|---|---|
| 庄园管理 Agent | 中大型物业 / 庄园的运营管家 | 资产台账、维保排程、租客/访客、供应商、财务流水、巡查 checklist |
| 农业 Agent | 田间到决策的农事助手 | 种植日历、灌溉/施肥建议、病虫害预警、产量估算、农机维保、收购价跟踪 |
| 酒店运营 Agent | 单店或小型连锁的中后台 | 预订/可用房、保洁排班、餐饮库存、收益管理（RevPAR/ADR）、OTA 渠道、客户档案 |
| 医学研究 Agent | 医研人员的文献到稿件助手 | PubMed / Cochrane 检索、临床试验注册库、数据集管理、统计脚本、引文管理、稿件草稿 |
| 制造业 Agent | 中小型工厂的车间 / 计划支持 | BOM、生产计划、QC 缺陷追踪、SCADA/MES 数据读取、OEE 报告、停机原因分析 |
| 教育 Agent | K12 / 培训机构的教务/教研 | 课程大纲、教案、出题 / 阅卷辅助、学情跟踪、家校沟通、学习分析 |
| 电商 Agent | DTC 卖家 / 多平台店主的运营中台 | 商品上架、库存、订单、客服回复、广告投放、竞品监控、物流跟踪 |

## 4. 整体架构

```
┌────────────────────────────────────────────────────────────┐
│  桌面壳 (PyWebView)                                         │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  前端 (Svelte SPA, 静态资源打包进 wheel)               │  │
│  │  - 角色切换器 / 对话 / 任务面板 / 队友 / 设置          │  │
│  └──────────────────────────────────────────────────────┘  │
│           │ HTTP/SSE (localhost:127.0.0.1:PORT)             │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  本地 FastAPI 服务（与 webview 同进程，uvicorn）       │  │
│  │  - POST /chat        send user message                │  │
│  │  - GET  /events      SSE stream (assistant tokens)    │  │
│  │  - POST /role/switch                                  │  │
│  │  - GET  /tasks /team /inbox                           │  │
│  │  - POST /config/*                                     │  │
│  └──────────────────────────────────────────────────────┘  │
│                       │                                    │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  Agent 核（基本是当前 gena 内核 + 角色子系统）         │  │
│  │  - RoleRegistry (加载 roles/<name>/role.yml)          │  │
│  │  - 角色化 ToolDispatcher (按 RoleProfile 过滤)        │  │
│  │  - MainAgent / Subagent / TeammateManager (已有)     │  │
│  │  - HookManager / TaskManager / MessageBus (已有)     │  │
│  │  - 每个 workspace 一份独立的 LLMClient/state         │  │
│  └──────────────────────────────────────────────────────┘  │
│                       │                                    │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  workspaces/<role>/                                   │  │
│  │    .gena.db .tasks .transcripts .team skills/         │  │
│  │    role-specific data files                           │  │
│  └──────────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────────┘
```

**三层职责**：
- **桌面壳**：渲染、状态显示、调本地 HTTP；**不含业务逻辑**
- **本地 FastAPI**：薄薄一层 HTTP 包装，转发给 Agent 核 —— 它的存在只是为了让 webview 用 HTTP 而不是 IPC 与 Python 对话，**不是为了远程访问**
- **Agent 核**：99% 复用现在的 gena 代码；新增的只有 `core/role_registry.py` 和按角色过滤工具

## 5. 角色子系统设计

### 5.1 RoleProfile —— 一切的起点

一个角色 = 一份 YAML：

```yaml
# roles/agriculture/role.yml
name: agriculture
display_name: "农业 Agent"
description: "田间到决策的农事助手"
version: "0.1.0"

# === 系统提示 ===
system_prompt_template: |
  You are an agriculture operations assistant working at {workdir}.
  Your job: crop planning, irrigation/fertilization advice, pest alerts,
  yield estimation, equipment maintenance.
  Always cite which sensor/dataset a recommendation is based on.
  Use the schedule_create tool for any recurring task ≥ daily.

# === 工具白名单 ===
tools:
  core:               # 永远加载（指 Tier 1 的子集；不写则全开）
    - bash
    - read_file
    - write_file
    - edit_file
    - TodoWrite
    - task_create
    - task_update
    - task_list
    - compress
    - read_inbox
    - send_message
  role_pack:          # 本角色的 Tier 2 工具
    - crop_calendar_get
    - irrigation_recommend
    - weather_forecast
    - pest_alert_lookup
    - yield_estimate
    - sensor_read
    - equipment_log
    - market_price_lookup
  enable_subagent: true       # 是否允许派子 agent（Explore / general-purpose）
  enable_teammates: false     # 是否允许 spawn_teammate（默认关，需要再开）
  enable_git: false           # git 工具默认关；开发型角色才开
  enable_ssh: false           # 同上

# === Skills（按需 load_skill）===
skills_dir: skills/agriculture       # 相对 workspace 的目录

# === 钩子（叠加在全局 hooks 之上）===
hooks_file: .claude/hooks.agriculture.json   # 不存在则不加载

# === Workspace ===
workspace: workspaces/agriculture/    # 该角色的独立工作目录

# === LLM 配置（可覆盖全局）===
llm:
  model: null         # null = 用全局默认
  max_tokens: 8000
  token_budget: 150000

# === 角色级配置（自定义键，工具自己读取）===
config:
  default_unit: "metric"
  default_currency: "CNY"
  weather_api_provider: "openweather"   # 工具内部按这个分发
```

### 5.2 RoleRegistry

```python
# core/role_registry.py
class RoleProfile:                  # dataclass，对应上面 YAML
    name: str
    display_name: str
    system_prompt_template: str
    core_tools: list[str]
    role_pack: list[str]
    enable_subagent: bool
    enable_teammates: bool
    enable_git: bool
    enable_ssh: bool
    skills_dir: Path
    hooks_file: Optional[Path]
    workspace: Path
    llm: dict
    config: dict

class RoleRegistry:
    def __init__(self, roles_dir: Path = WORKDIR / "roles"):
        self._profiles: dict[str, RoleProfile] = {}
        self._load_all(roles_dir)

    def list_roles(self) -> list[RoleProfile]: ...
    def get(self, name: str) -> RoleProfile: ...
    def reload(self) -> None: ...                # 热加载
```

### 5.3 ToolDispatcher 角色化改造

最小侵入的方式：

```python
class ToolDispatcher:
    def __init__(self, ..., role: RoleProfile, ...):
        self.role = role
        # 仍构造完整 handlers 字典
        self._all_handlers = {...}

    def get_handler(self, name):
        # 走白名单
        if not self._is_allowed(name):
            return None
        return self._all_handlers.get(name)

    def get_tools(self) -> list:
        # 只返回白名单内的工具 schema
        return [t for t in self._all_schemas if self._is_allowed(t["name"])]

    def _is_allowed(self, name: str) -> bool:
        if name in self.role.core_tools:
            return True
        if name in self.role.role_pack:
            return True
        # 类别开关
        if name.startswith("git_") and self.role.enable_git:
            return True
        if name.startswith("ssh_") and self.role.enable_ssh:
            return True
        if name == "task" and self.role.enable_subagent:
            return True
        if name in ("spawn_teammate", "list_teammates", "shutdown_request"):
            return self.role.enable_teammates
        return False
```

### 5.4 三种角色切换模型（❓ 待定）

| 模型 | 描述 | 优 | 劣 |
|---|---|---|---|
| **A. 单一切换** | 同一窗口同一对话，"切角色"会重新载入工具表 + system prompt，**清空当前对话** | 简单；用户认知负担最低 | 切角色后丢上下文，无法跨角色协作 |
| **B. 多 tab 并行** | 每个角色一个 tab，每个 tab 是独立的 `MainAgent` 实例、独立 history | 自然并行；每个 tab 状态独立 | UI 复杂；进程内多 LLMClient 实例 |
| **C. 联邦模式** | 始终一个 "Lead" 角色与用户对话；其他角色作为 **teammate** 在后台跑，Lead 通过 `send_message` 委派 | 强大；天然多角色协作；复用现有 TeammateManager | 用户不直接对话其他角色，授权链长，调试更难 |

**推荐**：先做 **A + B 混合** —— 默认 tab 视图（B），用户主动"以 X 身份继续"时进入单一切换（A）；联邦模式（C）作为高级用法后置到 2.x。

**❓ 决策点**：要不要直接上 C？还是先 A+B？建议先 A+B（成本可控，能验证工具分流的价值），跑通后再加 C。

> **更新（2026-05-24）**：本节 A/B/C 三选已被 §8.6 实测形态参考闭合 —— 采用"**角色 × 任务 二级树**"（任务为会话颗粒、角色为容器），不再纠结 A/B/C。详见 §8.6.2。

### 5.5 角色 vs 队友的关系

- **角色** = 用户**主动选择**与之对话的人设；运行在前台 tab，工具白名单严格
- **队友（teammate）** = 后台线程跑的另一个 Agent；今后可以"以角色身份创建"——即 `spawn_teammate(name="farm-watcher", role="agriculture", prompt=...)`

这意味着：
- `TeammateManager.spawn` 增加 `role: str = "default"` 参数
- 队友线程内部用 `RoleRegistry.get(role)` 拿 RoleProfile，初始化自己的工具表

## 6. 工具膨胀控制：四层模型

### 6.1 四层结构

```
┌─────────────────────────────────────────────────────────────┐
│  Tier 4 ─ Subagent 委托                                      │
│   "我现在不需要这个工具，让子 agent 用它的窄工具表去做"        │
│   例：电商 Agent 让 Explore 子 agent 去爬竞品页              │
├─────────────────────────────────────────────────────────────┤
│  Tier 3 ─ Skill on-demand（已有 SkillLoader）                │
│   工具描述只挂"skill 名"；详细 prompt 在 skills/<name>.md     │
│   模型自己决定何时 load_skill                                │
│   例：医学研究角色的 "PubMed 高级查询语法" skill              │
├─────────────────────────────────────────────────────────────┤
│  Tier 2 ─ Role pack（每角色 10-20 个）                       │
│   领域专用工具，进 system prompt 的 tool schema              │
│   切换角色时全量重载                                          │
├─────────────────────────────────────────────────────────────┤
│  Tier 1 ─ Core（10 个左右）                                  │
│   文件 / bash / todo / task / compress / 通信                │
│   所有角色共享                                                │
└─────────────────────────────────────────────────────────────┘
```

### 6.2 单角色提示词预算

按 Claude 4.x 的 100K-1M context，注意力衰减拐点在 ~30K，建议：

| 部分 | 预算 |
|---|---|
| System prompt（含角色定义） | ≤ 1.5K tokens |
| Core 工具 schema（10 个） | ≤ 2K tokens |
| Role pack schema（≤ 20 个） | ≤ 4K tokens |
| 已加载的 skills 概览 | ≤ 0.5K tokens |
| **合计 system overhead** | **≤ 8K tokens** |
| 对话历史预算 | 100K |
| 触发 auto_compact 阈值 | 100K（当前 `TOKEN_THRESHOLD`） |

对照当前 gena：系统侧 ~6K（一表 50 工具），加 14 个 skill 描述（每个 ~150 字）≈ 8K。把 50 个工具切成 10+20 后，**单角色降到 ~4K**，腾出 4K 给业务上下文。

### 6.3 Tier 升降原则

- **能进 Tier 1 的标准**：90% 以上的对话都会用到（如 `read_file`）。≤ 10 个为宜。
- **进 Tier 2 而不进 Skill 的标准**：高频使用（每个对话 ≥ 1 次），且参数化清晰
- **进 Skill 而不进 Tier 2 的标准**：低频但每次需要详细背景知识（如"PubMed 查询语法"、"GAAP 财务报表格式"）
- **进 Subagent 而不进当前工具表的标准**：需要海量探索（如"爬 100 个竞品页面")；让子 agent 跑独立工具集

### 6.4 量化目标（每角色）

| 指标 | 目标 |
|---|---|
| Tier 1 工具数 | 10 ± 2 |
| Tier 2 工具数 | 15 ± 5 |
| Skills 数 | 3-8（按需 load）|
| System overhead | ≤ 8K tokens |
| 平均对话工具命中率 | ≥ 80%（Tier 1+2 内的工具至少 80% 在 10 轮对话内被调用过） |

**80% 命中率**是验收 Tier 2 切分质量的关键指标 —— 长期低于 80% 说明该角色的 Tier 2 选得不够准。

## 7. 七个角色的工具包草案（未来扩展参考，atlas 当前不实现）

> **提示**：以下工具清单是**起点而非终点**，每个领域应当有该行业专家在 MVP 时审核与裁剪。
> 工具命名约定：`<domain>_<verb>_<noun>`，全小写下划线。

### 7.1 庄园管理 Agent (`estate`)

**典型工作流**：早晨巡查 → 收到保洁/维修上报 → 派单给供应商 → 跟进进度 → 月底出账单

**Tier 2 工具（~17 个）**：

```
asset_list                # 列资产（房屋/车辆/设备）
asset_get / asset_update  # 资产详情、状态/位置变更
maintenance_create        # 新建维保工单（含设备 ID、问题、紧急度）
maintenance_assign        # 派给指定供应商
maintenance_list          # 按状态/资产/日期范围筛
maintenance_close         # 关单 + 记录实际费用
tenant_list / tenant_get  # 租客/常驻人员档案
visitor_log               # 访客登记 / 出入记录
vendor_list / vendor_get  # 供应商档案 + 评分
invoice_create            # 生成账单（房租/物业费/水电）
invoice_list              # 待收/已收
expense_record            # 记一笔支出
finance_summary           # 按月/季出收支汇总
checklist_run             # 跑预设巡查清单（safety/cleaning/landscape）
notification_send         # 给租客群发（基于 send_message + 队友模板）
```

**Skills（按需 load）**：
- `estate-safety-checklist`：消防/电气/水系统年检要点
- `estate-tax-calendar`：物业相关税务节点
- `estate-lease-templates`：常见租约模板

**外部数据依赖**：本地 SQLite（资产/工单/账单）+ 可选对接物业管理 SaaS（如 Yardi、明源云）—— 第一版**全本地存储**，不做外部 API

### 7.2 农业 Agent (`agriculture`)

**典型工作流**：早晨看天气与土壤湿度 → 决定今日灌溉/施肥 → 下午记录田间观察 → 周末出周报

**Tier 2 工具（~16 个）**：

```
crop_calendar_get         # 当前作物在种植日历的哪个阶段
crop_plan_create          # 新增种植计划（地块/品种/起止日期）
irrigation_recommend      # 综合天气+土壤+作物给灌溉建议
fertilization_recommend   # 同上，施肥
weather_forecast          # 7 天天气（接 OpenWeather/和风等）
weather_history           # 30 天历史天气与累计降水
sensor_list               # 列出可读取的土壤/气象传感器
sensor_read               # 读单个传感器最新值
pest_alert_lookup         # 区域当前主要病虫害
yield_estimate            # 基于历史 + 当前长势的产量估算
field_observation_record  # 田间观察笔记（含图片）
equipment_list / equipment_log   # 农机台账与作业记录
market_price_lookup       # 当地主要农产品的最新收购价
harvest_record            # 收获登记
report_weekly             # 出周报模板
```

**Skills**：
- `agri-pest-handbook-<region>`：地区病虫害手册
- `agri-soil-interpretation`：土壤检测报告解读
- `agri-crop-rotation`：轮作搭配建议

**外部数据依赖**：天气 API（必需）；可选 IoT 平台（MQTT 或 HTTP）；卫星影像（高级用法，归 Skill）

### 7.3 酒店运营 Agent (`hotel`)

**Tier 2 工具（~18 个）**：

```
room_availability         # 指定日期范围的可用房（含房型）
reservation_list          # 当前/未来预订
reservation_create        # 新建预订（OTA/直订）
reservation_modify        # 改房型/日期/客人信息
reservation_cancel        # 取消（含退款策略）
guest_lookup              # 查客户档案（含历史入住/偏好）
guest_note_add            # 加客户备注（VIP/特殊需求）
housekeeping_status       # 按楼层/房间出保洁状态
housekeeping_assign       # 派单
fnb_inventory             # 餐饮库存余量
fnb_order_record          # 记一笔餐饮消费
revenue_today / revenue_period   # RevPAR/ADR/Occupancy 概览
ota_channel_sync          # 同步多 OTA 的房态与价格（Booking/Ctrip/Agoda）
review_list               # 拉近期 OTA 评论
forecast_occupancy        # 未来 7/30 天入住率预测
report_daily              # 出夜审报表
```

**Skills**：
- `hotel-revenue-mgmt`：基础 RM 概念（BAR、yield management）
- `hotel-night-audit-checklist`
- `hotel-ota-pricing-rules`

**外部依赖**：PMS（属性管理系统，如 Opera/Mews）—— 第一版**接 mock**，让模型熟悉数据形态；真实接入留到 §12.2 Phase B

### 7.4 医学研究 Agent (`med-research`)

> **重要**：本角色不做临床诊断，不做病人数据处理（HIPAA / 国内卫健委合规复杂）。**仅服务"科研流程"**。

**Tier 2 工具（~17 个）**：

```
pubmed_search             # 关键词 + 时间窗 + 期刊筛选
pubmed_fetch              # 拉详情 + 摘要 + 参考文献
cochrane_search           # 系统评价检索
clinicaltrials_search     # 临床试验注册库（NCT）
drug_lookup               # 药物基本信息（DrugBank/CHEMBL 公开数据）
dataset_register          # 登记一个本地数据集（路径/schema/许可）
dataset_list
stat_describe             # 跑 describe（pandas/scipy 子进程）
stat_test                 # t/ANOVA/Wilcoxon 等基础检验
plot_save                 # 出图保存为 PNG
citation_format           # 按 Vancouver/APA 格式化引用
manuscript_section_draft  # 起草 abstract/introduction/methods 段落
manuscript_outline        # 全文大纲
irb_checklist             # 伦理审查 checklist 模板
literature_synthesize     # 多文献综合到一段叙述（拉去重后摘要）
```

**Skills**：
- `med-pubmed-syntax`：MeSH 查询语法
- `med-prisma-flow`：PRISMA 系统评价流程
- `med-stat-choice`：哪种检验该用 t、ANOVA、还是非参数

**外部依赖**：PubMed E-utilities（免费）、ClinicalTrials.gov API（免费）、本地 Python `scipy`/`pandas` 子进程

### 7.5 制造业 Agent (`manufacturing`)

**Tier 2 工具（~18 个）**：

```
bom_lookup                # 物料清单（按产品/版本）
bom_explode               # 展开多级 BOM
inventory_query           # 仓库当前库存
inventory_reserve         # 预留物料
workorder_list / workorder_get      # 工单管理
workorder_create
workorder_update_status   # 推进工单状态
production_plan_view      # 当前生产计划（按设备/日期）
production_plan_adjust    # 调整计划
defect_log                # 记录质检缺陷
defect_summary            # 按类别/班次/产线汇总缺陷
oee_today / oee_period    # OEE 计算（可用率 × 性能 × 质量）
downtime_record           # 停机原因记录
downtime_pareto           # 停机原因 Pareto 图（出图 + 描述）
scada_read                # 读 SCADA/MES 实时点位
maintenance_schedule_get  # 预防性维保计划
```

**Skills**：
- `manuf-oee-formulas`
- `manuf-lean-five-whys`
- `manuf-iso9001-essentials`

**外部依赖**：ERP（SAP/Oracle/用友/金蝶 任选一）+ MES（西门子 Opcenter / 国产）—— **协议层用 OPC UA 或 OData**，第一版接 mock

### 7.6 教育 Agent (`education`)

**Tier 2 工具（~16 个）**：

```
curriculum_outline        # 按学段/学科生成课程大纲
lesson_plan_draft         # 单课时教案（含学习目标/活动/评估）
quiz_generate             # 出题（题型/难度/数量）
quiz_grade                # 阅卷辅助（含主观题评分维度）
student_list              # 学生名册（按班级）
student_progress_get      # 单生学习进度
class_progress_summary    # 班级整体表现
parent_message_draft      # 起草家校沟通短信/邮件
homework_assign           # 布置作业
homework_collect          # 收作业（含逾期标记）
analytics_class_health    # 班级学情概览（薄弱知识点/参与度）
plagiarism_check          # 查重（本地比对 + 可选第三方）
gradebook_export          # 导出成绩 CSV/Excel
calendar_event_create     # 排课表
resource_recommend        # 根据学情推荐教辅资源
```

**Skills**：
- `edu-blooms-taxonomy`
- `edu-rubric-templates`
- `edu-differentiated-instruction`：分层教学策略

**外部依赖**：可选对接 Moodle/Canvas LMS；第一版本地存储

### 7.7 电商 Agent (`ecommerce`)

**Tier 2 工具（~20 个，最复杂的角色）**：

```
product_list / product_get / product_create / product_update
inventory_query / inventory_adjust
order_list / order_get / order_fulfill / order_refund
customer_lookup / customer_message_draft
listing_optimize          # 优化标题/描述/关键词（基于品类与竞品）
listing_translate         # 多语言上架
ad_campaign_list / ad_campaign_create / ad_performance
competitor_track          # 跟踪指定竞品 SKU 价格 + 评分变化
review_summarize          # 近期评论摘要 + sentiment
shipping_label_create
return_process
sales_dashboard           # 销售/利润/转化率
promotion_create          # 促销活动配置
```

**Skills**：
- `ecom-seo-keyword-research`
- `ecom-ad-bidding-strategy`
- `ecom-international-shipping`

**外部依赖**（最多 / 最杂）：
- 平台：Shopify / WooCommerce / 淘宝 / 京东 / Amazon SP-API / TikTok Shop
- 广告：Meta / Google Ads / 巨量引擎
- 物流：顺丰/EMS/UPS/FedEx
- **设计取舍**：第一版只对接 **1 个平台** + **1 个广告** + **1 个物流**，其他放后续

## 8. 桌面壳设计

### 8.1 技术选型对比

| 方案 | 包体 | 内存 | 开发体验 | 与 Python 集成 | 推荐度 |
|---|---|---|---|---|---|
| **PyWebView** | ~40 MB | ~150 MB | 直接用 Python 启 webview，前后端同进程 | ⭐⭐⭐⭐⭐ 原生支持 | ✅ **推荐** |
| **Electron + Python sidecar** | ~150 MB | ~400 MB | 前端体验最好；Python 独立进程 | ⭐⭐⭐ 需 IPC | 备选 |
| **Tauri + Python sidecar** | ~15 MB | ~80 MB | Rust 壳；前端体验同 Electron | ⭐⭐⭐ 需 sidecar | 备选（轻量） |
| **PyQt6 / PySide6** | ~60 MB | ~200 MB | 完全原生 Qt 控件；不用前端 | ⭐⭐⭐⭐⭐ | 适合不想做前端的场景 |
| **Textual TUI** | ~10 MB | ~80 MB | 富终端界面，键盘流 | ⭐⭐⭐⭐⭐ | 适合"高级用户工具"定位 |

**推荐选 PyWebView**：
- 体积/内存适中
- 与 Python 同进程，没有 IPC 协议设计成本
- 前端用 web 技术栈，未来要做"云端版"时前端可直接复用
- 在 Windows 上用 EdgeWebView2（系统已带），不需要再带 Chromium

❓ **决策点**：是否更倾向 Electron（团队前端能力强，UX 要求高）或 PyQt（不想碰前端）？

### 8.2 前端技术栈（基于 PyWebView 推荐）

- **框架**：Svelte 5 / SvelteKit（静态导出）—— 轻、运行时小、对小团队友好
- **构建**：Vite
- **样式**：Tailwind CSS
- **状态**：内置 Svelte stores 就够
- **图标**：Lucide
- **代码块**：highlight.js（assistant 输出含代码时）
- **Markdown**：marked + DOMPurify

不引入 React/Vue 是为了**单人维护成本**最低；Svelte 模板编译后体积通常 < 30KB gzip。

### 8.3 进程模型

```
python -m gena.desktop
    └─ webview.create_window(...) (PyWebView)
    └─ 启动 uvicorn (FastAPI on 127.0.0.1:RANDOM_PORT)
    └─ 前端从打包的静态文件夹加载 → 调本地 API
    └─ Agent 核与 webview 同进程；HTTP 只是"前端唯一能用的协议"
```

**端口选择**：随机绑定到 127.0.0.1，启动时写到 `~/.gena/runtime.json`，前端在加载时从这个 hint 取（PyWebView 可注入 JS 全局变量解决）

### 8.4 主要 HTTP 接口（最小集）

| 方法 + 路径 | 用途 |
|---|---|
| `POST /chat` | `{role, text, images?}` → 入队 |
| `GET /events?session=X` | SSE 流：`assistant_token` / `tool_call` / `tool_result` / `agent_done` |
| `POST /role/switch` | 切换当前角色（A 模型）或开新 tab（B 模型） |
| `GET /roles` | 列出可用角色 |
| `GET /tasks` `POST /tasks/*` | 任务管理 |
| `GET /team` `POST /team/*` | 队友管理 |
| `GET /inbox` | lead 收件箱 |
| `GET /config` `POST /config` | 角色/全局配置读写 |
| `POST /workspace/switch` | 切换 workspace（不同的 7 个 role workspace） |
| `POST /cmd/compact` | 等价于 `/compact` |

### 8.5 UX 草图

```
┌───────────────────────────────────────────────────────────────┐
│  [电商]  [庄园]  [+ 新建对话]                        ⚙ 设置  │
├─────────────┬─────────────────────────────────────────────────┤
│  当前角色：│                                                   │
│ ▼电商 Agent │  USER:  今天广告 ROAS 怎么样                    │
│             │                                                   │
│ 任务 (3)    │  ASSISTANT: 我先用 ad_performance 拉…           │
│ - 上新 12款 │    [tool] ad_performance(date='today')          │
│ - 处理 退款 │    [result] ROAS=2.4, spend=¥3200…              │
│ - 周报      │                                                   │
│             │  ASSISTANT: 昨日 ROAS 2.4，spend ¥3200…         │
│ 队友 (1)    │                                                   │
│ - watcher   │  USER: 哪个 SKU 拖累的？                         │
│             │                                                   │
│ 收件箱 (0)  │  [输入框 ……………………………  ↑                       │
│             │   /img /tasks /team /inbox /compact /help        │
│             │   tokens: 12.3K / 100K   model: gpt-5.4          │
└─────────────┴─────────────────────────────────────────────────┘
```

## 8.6 界面参考(基于实测桌面 Agent 形态)

> §8.5 是早期 ASCII 草图。后来拿到一份成熟桌面 Agent 的形态参考(下图),布局与功能划分以本节为准——原 §8.5 仅作历史保留。

![桌面 UI 参考](images/桌面UI参考-MTC.png)

### 8.6.1 三段式布局

```
┌─────────────────────────────────────────────────────────────────┐
│  顶部菜单栏: [Logo] [编辑] [帮助]                  [_][□][×]    │
├──────────────┬──────────────────────────────────────────────────┤
│ ✚ 新建任务   │                                                  │
│ 📖 技能      │                标题 / 欢迎位                     │
│ ⏱ 自动化     │                (空状态: 模板卡 × N)               │
│              │                                                  │
│ ─────────    │                对话流                            │
│ 任务列表 ↕🔽 │                                                  │
│ 📁 apexAgent +                                                  │
│   • 你好     │                                                  │
│   ...        │                                                  │
│              │  ┌──────────────────────────────────────────┐    │
│              │  │ 输入框                                    │    │
│              │  ├──────────────────────────────────────────┤    │
│              │  │ 📎 附件          [模型 ▼]  🎤  ➤          │    │
│              │  └──────────────────────────────────────────┘    │
│              │  📺 本地 ▼     📂 选择文件夹(可选) ▼            │
│ ────────     │                                                  │
│ 👤 用户...   │                                                  │
└──────────────┴──────────────────────────────────────────────────┘
```

### 8.6.2 左侧栏 = "全局导航 + 任务列表"两段式

**上段(全局功能入口,固定 3 项)**:

| 入口 | 行为 | 对应本方案 |
|---|---|---|
| **✚ 新建任务**(`Ctrl+N`) | 弹起新对话(需选所属角色) | `POST /chat` 新会话 |
| **📖 技能** | 跳到 skill 管理页:列出当前角色的 skills、启停、上传新文档 | **填补此前 §5.1 仅有 `skills_dir` YAML 的 UI 空白**;补 `GET /roles/<r>/skills` `PATCH /roles/<r>/skills/<s>` |
| **⏱ 自动化** | 跳到周期任务管理页 | 后端完全复用 [周期任务方案.md](周期任务方案.md),前台细节见 §8.7 |

**下段(任务列表,按角色分组)**:

- 顶部带 折叠 ↕ / 过滤 🔽 图标
- 每个角色一个分组(图中 `apexAgent`);分组旁的 `+` = 在该角色下新建任务
- 分组内挂该角色下所有历史任务(图中 `你好`),点击恢复对话

**这覆盖了 §5.4 早期的 A/B/C 之争**:不是"切角色清空对话"(A),也不是"角色 = tab"(B),而是 **"角色 × 任务"二级树**:任务是会话颗粒,角色是任务的容器。切角色 = 在左栏选另一个分组下的任务;新建任务时显式绑定一个角色。**§5.4 ❓ 决策点视为已被本节闭合**,建议直接采纳本形态。

### 8.6.3 主区(对话 / 欢迎页)

- **空状态**:4-6 张快捷模板卡(图中:网页读取 / 调研分析 / 数据挖掘 / 文件管理)
  - 每张卡 = 一段预设 prompt,点击即填入输入框
  - 对应 §7 各角色"典型工作流"——每个 RoleProfile 内置 N 张模板,定义在 `roles/<name>/templates.yml`
- **对话状态**:标准消息流,工具调用与结果折叠展示
- 标题位可展示当前角色名 + 版本徽标(图中 `More Than Coding` + `BETA`)

### 8.6.4 底部输入区 = "输入 + 4 个选择器"

早期 §8.5 草图的最大缺失就是这块——本节是关键补充:

| 控件 | 位置 | 对应本方案 |
|---|---|---|
| 多行输入框 | 主体 | `POST /chat` body 主字段 |
| 📎 附件 | 工具栏左 | 图片输入(见 docs/图片支持方案.md)/ 文件挂载 |
| **🎯 模型选择**(`SOLO Auto Model ▼`) | 工具栏右 | **填补 §5.1 `llm.model` 仅 YAML 的 UI 空白**;接 `PATCH /chat/session/<id>/llm` 覆盖角色默认 |
| 🎤 麦克风 | 工具栏右 | 语音输入——**不做**(见 §2.2 / §15) |
| ➤ 发送 | 工具栏最右 | 提交 |
| **📺 运行环境**(`📺 本地 ▼`) | 输入框下方左 | MVP 只有"本地"档;留位给 §12.4 云端同步("远程"档) |
| **📁 工作目录**(`📂 选择文件夹(可选) ▼`) | 输入框下方右 | **填补 §10.1 工作目录仅自动隔离的 UI 空白**;本次任务可临时覆盖 RoleProfile 默认 workspace,不改文件 |

### 8.6.5 关键架构修正:模型 / workspace 颗粒度从 per-角色 → per-任务

模型选择和工作目录都放在输入框附近,意味着颗粒度是 **per-任务** 而非 per-角色——与 §5.1 RoleProfile 把 `llm.model` 与 `workspace` 写死的设计冲突。

**修正决定**:

- RoleProfile 的 `llm.model` 与 `workspace` 是**默认值**而非硬约束
- 新建任务时:从 RoleProfile 读默认;用户可在输入框工具区临时改
- `MainAgent` / `LLMClient` 的入参从"全局单例"改成"每会话注入"
- §附录 B 的改造表追加一条:**`MainAgent.__init__` 接受 `session_overrides: dict[str, Any]` 入参**(键:`llm_model`、`workspace`、未来可扩 `temperature`、`max_tokens` 等)

### 8.6.6 底栏

- 左下:用户头像 + 用户名(MVP 单机版可省略,留位为未来登录)
- 右下:下载 / 同步指示(留位 §12.4 云同步)

---

## 8.7 自动化页 —— 与"周期任务方案"对接

桌面壳左栏的 **⏱ 自动化** 入口,后端**完全复用** [docs/周期任务方案.md](周期任务方案.md):
`.schedules/<id>.json` 持久化 + scheduler 线程 + `schedule_create / schedule_list / schedule_delete` 工具 + 提醒型 / 自治型执行语义。

前台**只负责可视化**,不重写调度逻辑。

### 8.7.1 自动化页 UI 草图

```
┌────────────────────────────────────────────────────────────┐
│  自动化                                       [+ 新建]      │
├────────────────────────────────────────────────────────────┤
│  ☑ 每天早 9:00 拉 PR 列表         [自治] [agriculture]     │
│     上次: 2026-05-23 09:00   下次: 2026-05-24 09:00        │
│     ⓘ 详情  ⏸ 暂停  🗑 删除                                 │
│                                                            │
│  ☐ 每 30 分钟检查 API 健康        [提醒] [default]         │
│     上次: 2026-05-23 17:30   共触发 286 次                 │
│                                                            │
│  ...                                                       │
└────────────────────────────────────────────────────────────┘
```

### 8.7.2 新建 / 编辑表单字段

| 字段 | 控件 | 备注 |
|---|---|---|
| 名称 | text | 用作 `.schedules/<id>.json` 文件名与 inbox tag |
| 触发方式 | tab:cron / 间隔 / 时刻 | cron 写表达式;间隔写"每 N 分/时/天";时刻写 `HH:MM` + 周期 |
| 执行模式 | radio:**提醒型** / **自治型** | 默认提醒型;语义详见周期任务方案 §三 |
| 归属角色 | select(从 RoleRegistry 拉) | 自治型时,子 agent 拿这个 role 的工具表 |
| 动作类型 | radio:prompt / bash | 周期任务方案 §二目标 3 |
| 动作内容 | textarea | prompt 文本 或 bash 命令 |
| 启用状态 | toggle | 暂停 = 写 `enabled=false`,不删条目 |

### 8.7.3 HTTP 接口(补 §8.4)

| 方法 + 路径 | 用途 |
|---|---|
| `GET /automation` | 列条目(读 `.schedules/*.json`) |
| `POST /automation` | 新建(等价工具 `schedule_create`) |
| `GET /automation/<id>` | 详情 |
| `PATCH /automation/<id>` | 改字段 / 启停 |
| `DELETE /automation/<id>` | 删(等价 `schedule_delete`) |
| `GET /automation/<id>/runs` | 历史执行记录(读 `last_run` / `runs` 字段) |

### 8.7.4 与角色子系统的耦合

- 自动化条目"归属角色"字段**必填**,默认 = 创建时所在的角色分组
- 自治型触发时:`run_subagent(prompt, role=<归属角色>)`——要求周期任务方案的 `run_subagent` 调用补 `role` 入参(已在本方案 §附录 B `run_subagent` 行登记)
- 自动化条目存到 `workspaces/<role>/.schedules/` 而非全局——**per-role 隔离**

---

## 9. 多角色协作

### 9.1 同进程内三种协作方式

1. **用户切换角色**（A 模型）：手动切，无协作语义
2. **用户开多个 tab**（B 模型）：每个 tab 独立 Agent，彼此通过收件箱可互发消息（但不强制）
3. **跨角色 teammate**（C 模型，后置）：
   ```
   spawn_teammate(name="farm-advisor", role="agriculture",
                  prompt="处理庄园 #estate-3 区域的农田事务")
   ```
   - 庄园管理 Agent 派出一个农业 teammate
   - 该 teammate 拿农业 RoleProfile 的工具表
   - 通过 `send_message("estate", "...")` 回报

### 9.2 跨角色任务

`TaskManager` 已有 `owner` 字段，扩展 `role` 字段后：

```
task_list(role="agriculture", status="pending", owner=None)
```

让某角色只看本角色的待办，避免任务串台。

## 10. 持久化与隔离

### 10.1 Per-role workspace 布局

```
~/.gena/                                       # 全局
├── config.json                               # API token、端口偏好、最近角色
├── roles/                                    # 角色定义（可被用户编辑）
│   ├── estate/role.yml
│   ├── agriculture/role.yml
│   └── ...
└── workspaces/                               # 每角色一个独立空间
    ├── estate/
    │   ├── .gena.db                          # 该角色自己的 SQLite
    │   ├── .tasks/  .team/  .transcripts/    # 同当前 gena
    │   ├── skills/                           # 角色专有 skill 文档
    │   ├── data/                             # 业务数据（资产 csv 等）
    │   └── .claude/hooks.json                # 角色钩子
    ├── agriculture/...
    └── ...
```

切换角色 = 切换 `WORKDIR`。现在 `config/settings.py::WORKDIR = Path.cwd()` 要改成"按当前激活的 role 解析"。

### 10.2 共享 vs 隔离

| 数据 | 隔离 | 共享 |
|---|---|---|
| 任务 / 队友 / 收件箱 | ✅ per-role | — |
| transcripts | ✅ per-role | — |
| skill 文档 | ✅ per-role | 通用 skill（`skills/_global/`）共享 |
| LLM API token | — | ✅ 全局 |
| 钩子 | 角色钩子 + 全局钩子叠加 | ✅ 全局钩子全角色生效 |
| RoleProfile 本身 | — | ✅ 全局可读 |
| 跨角色 inbox | 默认隔离 | 允许"广播给所有角色"作为高级用法 |

### 10.3 数据库 schema 改造

当前 `.gena.db` 的表（tasks / messages）加 `role` 列：

```sql
ALTER TABLE tasks    ADD COLUMN role TEXT NOT NULL DEFAULT 'default';
ALTER TABLE messages ADD COLUMN role TEXT NOT NULL DEFAULT 'default';
CREATE INDEX idx_tasks_role    ON tasks(role, status);
CREATE INDEX idx_messages_role ON messages(role, to_, created);
```

读操作全部带 `WHERE role = ?`；写操作总是带当前激活 role。

## 11. 安全与权限

### 11.1 三道防线

1. **工具白名单**（RoleProfile）—— 角色压根看不到不该用的工具
2. **工具内部安全栏** —— 类似已有的 `git_*` / `ssh_*` 模式
3. **钩子审计**（已有）—— 角色级 + 全局 + matcher 精确匹配

### 11.2 凭据管理

- 全局 `~/.gena/secrets.json`（加密 / 至少 chmod 600）存 API key
- 角色配置里只引用 key 名（`{secrets.shopify_token}`），不内嵌实际值
- 桌面壳的"设置"页面提供 UI 录入

### 11.3 角色提权请求

低权角色（如教育）默认无 `bash` / `git_*`；如果在对话中需要这种能力，模型可以发出 `request_capability(tool="bash", reason="...")` 工具调用，弹窗让用户**临时**授权（只本会话有效）。

❓ **决策点**：是否引入"提权请求"机制？还是要授权就改 RoleProfile？建议先做后者（简单），后续看用户反馈再加前者。

## 12. 分期落地（atlas 版）

### 12.1 MVP（4 周内可演示）

**目标**：atlas 项目从 fork-gena 起步，跑通 **coding 角色（编程+架构+DevOps）+ 桌面壳**；只做这 1 个角色，但角色子系统骨架（RoleProfile / RoleRegistry / 工具白名单）完整，为未来扩展预留。

| Week | 工作项 |
|---|---|
| 1 | `core/role_registry.py` + RoleProfile dataclass + YAML 解析；`roles/coding/role.yml` 单角色定义；`ToolDispatcher` 接受 RoleProfile 过滤工具表；REPL `python main.py` 仍可用 |
| 2 | 桌面壳骨架：PyWebView + FastAPI；最小 `/chat` + `/events` SSE；前端先用静态 HTML（Svelte 后置到 Phase B） |
| 3 | 完整对话 UI（模板卡 / 输入框 / 模型选择 / 工作目录选择 / 自动化入口）；任务列表面板（按 coding 角色分组） |
| 4 | 任务 / 队友 / 收件箱面板 + 自动化页（对接 [周期任务方案.md](周期任务方案.md)）；PyInstaller 打包成 `.exe`；冒烟测试 |

**验收**：双击 `atlas.exe` → 默认 coding 角色 → 完成一次"打开 E:/SomeProject → 让我帮你重构这个函数"对话，system overhead < 8K，打包后 `.exe` ≤ 80 MB。

### 12.2 Phase B（再 4 周）

- 前端升级：Svelte + Tailwind 完整 UI（模板卡可视化 / 任务历史卡 / 自动化条目卡）
- 自动化页完整功能（新建 / 编辑 / 暂停 / 历史回看）
- skill 管理 UI（列表 / 启停 / 上传 .md 文档）
- 多 IDE 集成探索（VSCode 扩展 / JetBrains 插件——通过本地 HTTP 接 atlas 后端）

### 12.3 Phase C（再 6 周）

- 角色子系统的"第二个角色"落地：选 §附录 C 推荐的"庄园管理"或"电商"做完整 Tier 2 工具，**验证多角色框架真的 work**（这是本方案的核心假设，必须在 atlas 里证伪过）
- 跨角色 teammate（§5.4 C 模型）
- macOS 打包验证（PyInstaller 跨平台）
- 数据导出（CSV / Excel）

### 12.4 Phase D（后续无固定时间）

- §3 / §7 列出的其他行业角色逐个落地（视用户需求）
- 提权请求机制（如选做）
- 多用户 / 云端同步（如有需求）
- 移动伴侣端（仅查看 + 通知，不做编辑）

## 13. 验收

### 13.1 MVP 验收 checklist

- [ ] `python -m gena.desktop` 在 Windows 双击启动，2 秒内出现窗口
- [ ] 角色选择器列出 7 个角色（至少 1 个工具完整，其他可只有名字）
- [ ] 切换角色后工具表实际重载（在前端能看到工具数量变化）
- [ ] 选定的 MVP 角色：发起 5 个不同场景对话，每次都能 ≤ 3 轮内完成
- [ ] 现有 CLI 入口 `python main.py` 仍可用（向后兼容）
- [ ] 现有 87 → 136 测试全绿
- [ ] 新增测试覆盖：RoleProfile 加载、ToolDispatcher 角色过滤、HTTP 接口
- [ ] system overhead < 8K tokens（角色切换后用 `/debug-tokens` 命令查看）
- [ ] 打包后的 .exe 体积 ≤ 80 MB

### 13.2 长期质量指标

- 工具命中率（80% 目标）：在 100 次对话采样中，Tier 2 工具的累积命中率
- system overhead：每角色实测 + 警戒线 10K
- 每角色平均对话长度：辅助衡量"工具是否够用"
- 用户切角色频次：高频切换可能意味着角色边界划错

## 14. 风险与权衡

| 风险 | 缓解 |
|---|---|
| **七个角色都做完工程量大** | MVP 只做 1 个 + 其他全 stub；每个角色独立 PR |
| **领域工具设计需要专家** | RoleProfile 是 YAML，**让用户/专家可自助编辑**，降低我们闭门造车的风险 |
| **PyWebView 在 macOS 上表现差** | MVP 先只做 Windows；macOS 用 PyQt 备选 |
| **本地 HTTP 服务可能被其他程序探测** | 绑定 127.0.0.1 + 随机端口 + token header 校验 |
| **多 tab 共享 LLM 客户端会撞 rate limit** | 同进程内串行 LLM 调用（加 semaphore），自然排队 |
| **工具表切换后历史无效** | 切换时弹窗"当前对话将归档到当前角色 transcripts"，让用户确认 |
| **角色之间数据泄露**（电商角色看到医学数据） | per-workspace 物理隔离；DB 行级 role 过滤；CI 加 lint 防 cross-role 引用 |
| **桌面壳与现有 CLI 双维护** | CLI 入口只是 thin wrapper：调同一套 Agent 核 + 一个 fake "default" 角色 |
| **YAML 配置出错难诊断** | RoleProfile 加载失败时给详细行号错误；CI 跑 schema 校验 |
| **领域工具是 mock 时，模型可能编造数据** | 在 mock 工具的返回里**明确标 `[MOCK]`**，让模型知道 |

## 15. 不做的事

- ❌ 实时音视频
- ❌ 多用户 / 多终端同步（MVP 范围）
- ❌ Web 远程访问（无远程协议设计）
- ❌ 把现有 50 个工具"重写"—— 直接复用，只是按角色筛
- ❌ 自研 RAG / 向量库 —— 让模型自己 search + skill 文档化
- ❌ 自动构建领域工具 —— Tier 2 必须手工设计 + 专家审核
- ❌ 替换 LLM 网关 —— 仍 Anthropic Messages 兼容
- ❌ 复杂权限模型（RBAC、SSO）—— 桌面单用户

## 16. 下一步动作清单（按顺序）

1. ~~**拍板 §5.4 的角色切换模型**（A 单切 / B 多 tab / A+B 混合 / C 联邦）~~ ✅ 已被 §8.6 实测参考闭合 → 采纳"角色 × 任务"二级树
2. **拍板 §8.1 的桌面壳选型**（PyWebView / Electron / Tauri / PyQt）
3. **拍板 §12.1 的 MVP 角色**（推荐：电商 或 庄园管理）
4. **拍板 §11.3 的提权请求**（要 / 不要）
5. 我出 MVP 拆解任务（一个 issue 一条）
6. 实现 RoleProfile / RoleRegistry / ToolDispatcher 角色化（第一周）
7. 桌面壳骨架（第二周）
8. MVP 角色工具实装（第三周）
9. UI + 打包 + 冒烟（第四周）

---

## 附录 A：RoleProfile YAML 完整 schema

```yaml
# 必填
name: str                          # 全局唯一，kebab-case
display_name: str
system_prompt_template: str        # 支持 {workdir} 等占位

# 工具
tools:
  core: list[str]                  # 留空 = 全部 Core 工具
  role_pack: list[str]
  enable_subagent: bool = true
  enable_teammates: bool = false
  enable_git: bool = false
  enable_ssh: bool = false

# 可选
version: str = "0.1.0"
description: str = ""
skills_dir: str = "skills/{name}"        # 相对 workspace
hooks_file: str = ".claude/hooks.{name}.json"
workspace: str = "workspaces/{name}"     # 相对 ~/.gena/

# LLM 覆盖（不写 = 用全局默认）
llm:
  model: str | null
  max_tokens: int
  token_budget: int

# 角色自定义配置（工具内部读取）
config:
  <任意键值>
```

加载校验失败时（必填缺失 / 类型错 / workspace 已被其他角色占用）抛 RoleProfileError，**不允许 fallback**。

## 附录 B：与现有功能对照表

| 现有 | 改造方式 |
|---|---|
| `MainAgent` | 加 `role: RoleProfile` 入参；`system_prompt` 由模板填充；工具表通过 RoleProfile 过滤；**追加 `session_overrides: dict` 入参**（支持 per-任务 覆盖 `llm_model` / `workspace`，见 §8.6.5） |
| `ToolDispatcher` | 加 `role` 入参；`get_handler` / `get_tools` 按白名单过滤 |
| `SkillLoader` | 加 `role` 入参；`skills_dir = role.skills_dir` |
| `TaskManager` | 表增 `role` 列；所有查询 + 写入带当前 role |
| `MessageBus` | 同上；teammate 跨角色发消息时 role 字段记录目标角色 |
| `TeammateManager` | `spawn(role=...)` 入参；线程内用对应 RoleProfile 初始化 |
| `HookManager` | per-role hooks 文件优先，叠加全局 hooks |
| `run_subagent` | 入参加 `role: Optional[str]`；不传则继承 caller |
| `auto_compact` | 不变；按 workspace 落 transcripts |
| `git_tools.py` | 不变；只是 RoleProfile.enable_git=false 时 ToolDispatcher 不暴露 |
| `ssh_tools.py` | 同 git |
| `LLMClient` | 不变 |
| `BudgetController` / `LoopDetector` / `ProgressTracker` | 不变 |
| CLI `main.py` | 改成 `--role <name>` 启动；默认 role="default"（保留旧行为） |

## 附录 C：MVP 角色推荐表（未来扩展参考）

| 角色 | 推荐度 | 理由 |
|---|---|---|
| 电商 | ⭐⭐⭐⭐ | 流程清晰、可量化指标多、外部 API 有公开版本（Shopify dev store） |
| 庄园管理 | ⭐⭐⭐⭐⭐ | **最推荐** —— 全本地数据、无外部 API 依赖、覆盖度好、能完整跑通"工具白名单价值" |
| 农业 | ⭐⭐⭐ | 天气 API 现成，但传感器/IoT 接入复杂 |
| 教育 | ⭐⭐⭐ | 业务清晰，但 LMS 集成耗时 |
| 酒店 | ⭐⭐ | PMS 接入成本高 |
| 制造业 | ⭐⭐ | ERP/MES 接入成本极高 |
| 医学研究 | ⭐⭐ | PubMed 简单但 stats 工具复杂 |

**强烈建议 MVP 用「庄园管理」**：纯本地数据库 + CRUD 工具，能在 4 周内做出一个真正可用的 demo，不被外部 API 拖延。

---

> **本方案文档版本**：v0.1 (2026-05-23)
> 待 §16 的四个决策点拍板后，我会出"MVP 工程拆解"，把第 1-4 周的每周细化到 PR 级别。
