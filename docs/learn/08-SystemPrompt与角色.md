# 08 · System Prompt 与角色

> **一句话定位**：system prompt 是 Agent 的"人格与说明书"——它定义了模型是谁、遵守什么规矩、有哪些工具和技能。atlas 把这份说明书做成了**角色（role）模板**：一个 YAML 文件描述一个角色，启动时渲染成最终的 system prompt。这一篇讲这份"说明书"是怎么拼出来的。

对应源码：`agents/main_agent.py` 的 `_render_system_prompt`（`main_agent.py:170`）、`core/role_registry.py`、`roles/coding/role.yml`。

---

## 一、生活类比：新员工的入职说明书

模型每次被调用，都像一个**失忆的新员工**——它不记得上一轮对话之外的任何背景。system prompt 就是每次上工前塞给它的**入职说明书**，一口气交代清楚：

- **你是谁**："你是 atlas，一位专业的软件工程师助手。"
- **你在哪**："工作目录在 E:\AIAgent\atlas。"
- **你的职责**："编程、架构设计、DevOps……"
- **你的铁律**："任何 edit_file 前必须先 read_file；commit 信息要写 why……"
- **你能查什么资料**：（技能目录，来自第 07 篇）
- **你不能干什么**：（循环防护规则）

说明书写得好不好，直接决定模型行为好不好。**system prompt 是控制 Agent 行为最直接、最高杠杆的地方**——很多时候"模型做得不对"，改 prompt 比改代码更管用。

---

## 二、system prompt 从哪来：角色模板

atlas 不把 system prompt 硬编码在 Python 里，而是放在**角色定义文件** `roles/coding/role.yml`。打开它，最关键的是 `system_prompt_template` 字段：

```yaml
# roles/coding/role.yml
name: coding
display_name: "编程助手 (Coding)"

system_prompt_template: |
  你是 atlas，一位专业的软件工程师助手，工作目录在 {workdir}。

  你的工作领域：
  - **编程**：代码生成、重构、调试、单元测试编写、PR 审阅
  - **架构设计**：技术选型、模块边界、API 设计...
  - **DevOps**：git 工作流、SSH 远程操作、CI/CD 脚本...

  关键原则：
  1. **先读再写**：任何 edit_file 前必须先 read_file
  2. **谨慎执行有副作用的操作**：先用 task_create 登记，问用户确认
  3. **架构决策必留 .md**
  4. **commit 信息要写"why"**
  5. **测试是第一公民**

  当用户的需求模糊时，先用 1-2 个问题澄清，不要直接开干。
```

注意里面的 `{workdir}`——这是个**占位符**，渲染时会被真实工作目录替换。模板还有个（这里没显示的）`{skills}` 占位，会被第 07 篇的技能目录替换。

**为什么用 YAML 而不是写死在代码里？** 因为 atlas 定位是"多角色平台"。将来加个"客服角色""数据分析角色"，只需新建一个 `roles/xxx/role.yml`，不用改任何 Python。**配置与代码分离**，这是可扩展性的关键。

---

## 三、角色文件怎么被读进来：RoleRegistry

`roles/coding/role.yml` 这个文件，由 `RoleRegistry`（`role_registry.py:73`）负责加载。启动时（`main.py:91`）：

```python
role = get_registry().get("coding")     # 拿到 coding 角色的 RoleProfile
```

`get_registry()` 返回一个全局单例，它启动时扫描整个 `roles/` 目录，把每个子目录里的 `role.yml` 解析成一个 `RoleProfile` 对象（`role_registry.py:100`）：

```python
for role_dir in sorted(self._roles_dir.iterdir()):
    role_yml = role_dir / "role.yml"
    if not role_yml.exists(): continue
    profile = self._load_one(role_dir)          # 解析成 RoleProfile
    self._profiles[profile.name] = profile
```

`RoleProfile`（`role_registry.py:37`）就是一个数据类，把 YAML 里的字段一一映射成 Python 属性：

```python
@dataclass
class RoleProfile:
    name: str
    display_name: str
    system_prompt_template: str = ""      # ← 上一节那段模板
    # 工具白名单（第 03 篇用过这些！）
    core_tools: list = ...
    enable_git: bool = False
    enable_ssh: bool = False
    enable_teammates: bool = False
    ...
```

**看出来了吗**：第 03 篇讲权限时用的 `role.enable_git`、`role.core_tools`，就是从这个 YAML 文件读出来的。**一个角色文件同时定义了两件事：它的"人格"（system_prompt_template）和它的"能力边界"（工具白名单）。** 人格和权限，在一个文件里统一管理。

加载时还有基本校验（`role_registry.py:126`）：`name` 和 `display_name` 必填、不能有重名角色，缺了就抛 `RoleProfileError`。这保证坏的角色文件早暴露，而不是运行到一半才崩。

---

## 四、模板怎么变成最终 prompt：`_render_system_prompt`

有了 `RoleProfile`，`MainAgent` 在初始化时把模板"渲染"成最终字符串。看 `_render_system_prompt`（`main_agent.py:170`）：

```python
def _render_system_prompt(self, workdir):
    if self.role and self.role.system_prompt_template:
        return self.role.system_prompt_template.format(
            workdir=workdir,                          # 填 {workdir} 占位
            skills=self.skill_loader.descriptions(),  # 填 {skills} 占位（第 07 篇）
        ) + LOOP_GUARD_PROMPT_TAIL                     # ★ 末尾拼上循环防护规则
    # role=None 时的兜底：一段硬编码的默认 prompt
    return f"""You are a coding agent at {workdir}. ...
{LOOP_GUARD_PROMPT_TAIL.lstrip()}"""
```

三步组装：
1. 取角色模板里的 `system_prompt_template`。
2. 用 `.format()` 把 `{workdir}`、`{skills}` 两个占位替换成真实值。
3. **末尾拼接 `LOOP_GUARD_PROMPT_TAIL`**。

第 3 步很有意思。`LOOP_GUARD_PROMPT_TAIL`（`main_agent.py:51`）是一段所有角色**共享**的循环防护提示：

```python
LOOP_GUARD_PROMPT_TAIL = f"""
CRITICAL LOOP PREVENTION RULES:
1. Maximum {MAX_AGENT_ROUNDS} tool-calling rounds per request.
2. Maximum {MAX_TOOL_CALLS} total tool calls per request.
...
4. If tool returns NO_CHANGE twice, avoid repeating same call.
5. If no progress after several rounds, conclude with summary.
"""
```

回忆第 04 篇：四道闸门是**机制层**的硬防护（代码强制叫停）。而这段 prompt 是**提示层**的软防护——它把那些限制"告诉"模型，让模型**自己**尽量别撞线。注意它还呼应了第 02 篇的 `NO_CHANGE`：明确告诉模型"工具返回 NO_CHANGE 两次就别再调了"。

**软硬结合**：prompt 让模型自觉（软），闸门兜底强制（硬）。两层都有，才既减少无谓调用、又保证极端情况一定能停。

这段渲染好的 prompt 存进 `self.system_prompt`（`main_agent.py:152`），之后每轮调 LLM 都作为 `system` 参数发出去（回忆第 01 篇 3.4 节）。

---

## 五、进阶：per-会话覆盖 workspace

还有一个体现"灵活性"的设计：`_effective_system_prompt`（`main_agent.py:186`）。

```python
def _effective_system_prompt(self):
    workspace_override = self.session_overrides.get("workspace")
    if workspace_override:
        return self._render_system_prompt(workspace_override)   # 临时换个 workdir 重渲染
    return self.system_prompt
```

场景：桌面壳（GUI 版）里用户可能想临时切换"我这次要操作的目录"。这时不用重建整个 Agent，只要往 `session_overrides` 塞个 `workspace`，下一次 LLM 调用的 system prompt 里 `{workdir}` 就会变成新目录。

注意源码注释（`main_agent.py:186`）的诚实说明：MVP 阶段这只是**告诉模型**"用户希望操作的目录"，工具实际执行仍走全局 `WORKDIR`（`safe_path` 不变）。也就是说，它靠"提示模型用绝对路径定位"来实现，而非真正改变工具的根目录。这是"先用 prompt 引导、以后再补机制"的务实取舍。

---

## 六、一次 system prompt 的组装全景

```
   roles/coding/role.yml
        │  (启动时)
        ▼
   RoleRegistry.get("coding")  ──►  RoleProfile 对象
        │                            ├─ system_prompt_template（人格）
        │                            └─ enable_git/ssh/... （权限，第 03 篇）
        ▼
   MainAgent._render_system_prompt(WORKDIR)
        │  ① 取模板
        │  ② .format 填入 {workdir} + {skills}（第 07 篇）
        │  ③ 拼接 LOOP_GUARD_PROMPT_TAIL（第 04 篇的软防护）
        ▼
   self.system_prompt  ──►  每轮 LLM 调用作为 system 参数发出
```

一份小小的 YAML，经过这条流水线，变成了模型每次上工都读到的完整"说明书"。

---

## 七、动手实验

1. **看当前 prompt**：读 `roles/coding/role.yml` 的 `system_prompt_template`，这就是模型人格的来源。想想那五条"关键原则"会如何影响它的行为。

2. **改人格试试**：在 `system_prompt_template` 里加一条原则，比如 `6. 回答时必须先给结论，再给理由`。重启后对话，观察风格变化。这是体会"prompt 是最高杠杆"的最快方式。（实验完可改回。）

3. **验证软硬两层防护**：读 `main_agent.py:51` 的 `LOOP_GUARD_PROMPT_TAIL`，对照第 04 篇的四道闸门。列出"哪条 prompt 规则对应哪道闸门"，理解"软提示 + 硬机制"的配合。

4. **切角色（概念）**：`roles/` 下现在只有 `coding`。想象你复制一份改成 `roles/writer/role.yml`，把 `enable_git/ssh` 全设 `false`、换一段写作人格。再看 `RoleRegistry._load_all` 会自动发现它——这就是"加角色不改代码"。

---

## 八、小结

- system prompt 是 Agent 的"入职说明书"：每次上工告诉失忆的模型"你是谁、守什么规矩、有什么工具和技能"。它是**控制 Agent 行为的最高杠杆**。
- atlas 把它做成**角色模板**（`role.yml`），配置与代码分离，加角色不改 Python。
- 一个角色文件同时定义**人格**（`system_prompt_template`）和**能力边界**（工具白名单，第 03 篇）。
- 渲染三步：取模板 → 填 `{workdir}`/`{skills}` 占位 → 拼 `LOOP_GUARD_PROMPT_TAIL`（把第 04 篇的硬限制以软提示形式告诉模型）。
- 软（prompt 自觉）+ 硬（闸门强制）双层防护，是 atlas 一以贯之的思路。

**如果没有精心设计的 system prompt 会怎样？** 模型会像个没培训就上岗的新人——能力都在，但不知道规矩、乱用工具、行为飘忽。system prompt 是把"通用模型"调教成"称职助手"的第一道、也是最重要的一道工序。

下一篇：如果你想在"工具执行前后"插入自己的逻辑（比如禁止某些命令、记录审计日志），而又不想改 atlas 源码，怎么办？这就是**钩子机制**。

---

**上一篇 → [07 · Skills 技能加载](07-Skills技能加载.md)** ｜ **下一篇 → [09 · 钩子机制](09-钩子机制.md)**
