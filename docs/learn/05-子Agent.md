# 05 · 子 Agent

> **一句话定位**：有些活儿又杂又占地方——比如"把整个代码库翻一遍，找出所有用到数据库的地方"。如果主 Agent 亲自干，它的对话历史会被几十个文件的内容塞爆。解法：派一个**子 Agent（subagent）**去独立干，干完只回一句摘要。这一篇讲这个"派小弟"的机制。

对应源码：`agents/subagent.py` 的 `run_subagent`。

---

## 一、生活类比：老板派实习生去查资料

主 Agent 是老板，正在跟你（用户）对话。你问了个需要翻大量资料的问题。老板有两个选择：

- **亲自翻**：把 50 份资料一份份搬到自己桌上看。桌子（上下文）很快堆满，正事都没法谈了。
- **派实习生**：叫来一个实习生，说"你去把这 50 份资料翻一遍，就告诉我'哪些提到了 X'"。实习生在**自己的办公室**（独立上下文）翻，翻完只给老板一张便签："第 3、7、22 份提到了 X"。老板的桌子始终干净。

子 Agent 就是这个实习生。它的价值是**上下文隔离**：脏活累活产生的一大堆中间信息（文件全文、命令输出）留在子 Agent 那儿，主 Agent 只收到一段浓缩摘要。

```
   主 Agent（老板）
   历史: [用户问题] [task工具调用] [一句摘要]  ← 干净！
        │
        │ task(prompt="翻遍代码库找数据库用法", agent_type="Explore")
        ▼
   ┌─────────────────────────────────────────┐
   │  子 Agent（实习生），独立的对话历史          │
   │  读 file1 → 读 file2 → grep → 读 file3 ... │  ← 几十条中间记录
   │  ...全留在这里，主 Agent 看不到...           │
   │  最后：产出一段摘要                          │
   └─────────────────────────────────────────┘
        │
        ▼
   只有这段摘要回到主 Agent
```

主 Agent 怎么派小弟？就是调一个叫 `task` 的工具（第 02 篇菜单里见过）。它的 handler（`tool_dispatcher.py:113`）直接调 `run_subagent`：

```python
"task": lambda **kw: run_subagent(kw["prompt"], kw.get("agent_type", "Explore"), hook_manager=self.hooks),
```

---

## 二、两种实习生：Explore（只读）vs general-purpose（读写）

`run_subagent`（`subagent.py:59`）接受一个 `agent_type`，决定这个子 Agent 的"权限级别"：

| 类型 | 能力 | 用途 | 类比 |
|------|------|------|------|
| `Explore`（默认） | **只读**：bash、read_file、git 查看、ssh 只读 | 调研、搜索、"找出 X 在哪" | 只让看资料的实习生 |
| `general-purpose` | 读 **+ 写**：再加 write_file、edit_file、git 提交等 | 真正改文件的隔离任务 | 能动手改东西的实习生 |

这个区别体现在两处。第一，**system prompt 不同**（`subagent.py:40`）：

```python
_SYS_PROMPT_EXPLORE = (
    "You are a subagent in read-only Explore mode. "
    "You have ONLY read tools ... DO NOT attempt to write or edit files. "
    "Be concise: gather facts, then summarize findings in the final message. ..."
)
_SYS_PROMPT_GENERAL = (
    "You are a subagent in general-purpose mode with read AND write tools ..."
)
```

第二，**工具集不同**。子 Agent 有一份**独立硬编码**的工具清单（`subagent.py:86`），基础是只读工具；只有当 `agent_type != "Explore"` 时，才追加写工具（`subagent.py:130`）：

```python
if agent_type != "Explore":
    sub_tools += [
        {"name": "write_file", ...},
        {"name": "edit_file", ...},
        {"name": "git_add", ...}, {"name": "git_commit", ...}, ...
    ]
```

> **⚠️ 一个重要提醒**：子 Agent **不复用**第 02、03 篇讲的 `ToolDispatcher`！它有自己独立的 `sub_tools`（菜单）和 `sub_handlers`（后厨）。项目 `CLAUDE.md` 特意强调："如果给主 Agent 加了重要的新工具，要判断是否需要同步加到 subagent。"——两套工具表，改一处不会自动影响另一处。这是初学者容易踩的坑。

为什么 Explore 只读这么重要？回忆第 03 篇结尾：`bash` 是最难约束的工具，"给谁写权限"本身就是重要决策。调研类任务只需要看，不需要改，那就**只给只读工具**——最小权限原则，从源头杜绝实习生手滑改坏东西。

---

## 三、子 Agent 的内循环

`run_subagent` 内部也是一个循环——和第 01 篇的主循环**骨架相同**，但更精简。看 `subagent.py:231`：

```python
sub_msgs = [{"role": "user", "content": prompt}]      # 子 Agent 的独立历史，从任务描述开始
for _ in range(SUB_MAX_ROUNDS):                       # 硬上限 30 轮（subagent.py:37）
    resp = client.create_message(messages=sub_msgs, system=sys_prompt, tools=sub_tools, ...)
    sub_msgs.append({"role": "assistant", "content": resp["content"]})

    if resp["stop_reason"] != "tool_use":             # 不调工具了 → 有最终答案，跳出
        break

    # 循环防护（和主 Agent 共用同一批检测器，第 04 篇）
    tool_calls = [b for b in resp["content"] if b["type"] == "tool_use"]
    for tc in tool_calls:
        if loop_detector.add_call(tc["name"], tc["input"]):   # 重复检测
            forced_stop_reason = f"Loop detected: {tc['name']}"
            ...break

    # 执行工具（每个都包 try/except，错误转成 tool_result 喂回）
    results = []
    for block in resp["content"]:
        if block["type"] != "tool_use": continue
        try:
            handler = sub_handlers.get(block["name"])
            output = handler(**tool_input)
        except Exception as e:
            output = f"Tool {block['name']} failed: ..."      # 报错不崩，喂回给子 Agent
        results.append({"type": "tool_result", "tool_use_id": block["id"], "content": ...})
    sub_msgs.append({"role": "user", "content": results})

    if progress_tracker.add_result(results):          # 无进展检测
        forced_stop_reason = "No progress detected ..."
        break
```

对照第 01、04 篇，你会发现它是主循环的"简化版"：

| 机制 | 主 Agent | 子 Agent |
|------|----------|----------|
| 循环骨架 | ✅ | ✅ 一样 |
| 重复检测 / 无进展检测 | ✅ | ✅ 复用同样的检测器 |
| 硬上限 | 多个可配阈值 | 只有 1 个：30 轮（`SUB_MAX_ROUNDS`）|
| 预算控制（超时/token） | ✅ | ❌ 没有 |
| 压缩、后台通知、收件箱 | ✅ | ❌ 没有 |

源码注释（`subagent.py:10`）解释了为什么砍这么多：**子 Agent 是"用完即弃"的短任务，30 轮硬上限 + 重复/无进展检测已经足够避免它烧太多 token**，不需要主 Agent 那套完整的预算和压缩机制。**简单，是因为它的生命周期短。**

---

## 四、收尾：把一堆过程浓缩成一句摘要

子 Agent 干完后要"交便签"。有两条路径产出这段摘要：

**正常结束**（模型自己说完了，`subagent.py:428`）：

```python
if outcome is None:
    outcome = "".join(b["text"] for b in resp["content"] if b["type"] == "text") or "(no summary)"
```

即取模型最后一次回复里的文本。

**被循环防护打断**（`subagent.py:387`）：这时模型可能还在调工具没来得及总结，于是像主 Agent 的 `_force_conclusion` 一样，再请一次**无工具**的 LLM 让它收尾：

```python
if forced_stop_reason and resp is not None:
    guardrail_msg = {"role": "user", "content": "<loop-guard>\nStop tool usage. ... Provide a concise final summary ...\n</loop-guard>"}
    final = client.create_message(messages=[*sub_msgs, guardrail_msg], system=sys_prompt, tools=None, max_tokens=800)
    outcome = "".join(b.get("text", "") for b in final.get("content", []) if b.get("type") == "text")
```

无论哪条路径，`run_subagent` 最终 `return outcome`——**一个字符串**。这个字符串回到 `task` 工具的调用处，变成主 Agent 收到的 `tool_result`。主 Agent 的历史里，一次庞大的调研只留下这一句话。

**这就是子 Agent 的全部意义：用一次隔离的循环，把"过程"和"结论"分离，只把结论带回主线。**

---

## 五、什么时候该派子 Agent？

一个实用的判断标准：

- ✅ **适合派**：任务会产生大量中间信息但你只要结论（"搜遍代码库找 X"、"把这 20 个文件各读一遍总结架构"）。
- ✅ **适合派**：任务相对独立，不需要和用户来回确认。
- ❌ **不适合派**：任务需要频繁跟用户对话、需要主 Agent 的完整上下文、或者只是一两步就能完成（那还不如主 Agent 直接干，省一次派发开销）。

对比一下"子 Agent"和后面第 10 篇的"队友（teammate）"：

| | 子 Agent | 队友（teammate）|
|---|---|---|
| 生命周期 | 用完即弃（一次任务）| 长期驻留（后台线程持续跑）|
| 上下文 | 一次性隔离 | 独立且持续 |
| 通信 | 只在结束时回一段摘要 | 靠消息总线随时收发信 |
| 适合 | 一次性的调研/隔离改动 | 需要长期并行推进的活 |

简单说：**子 Agent 是"叫来干一票就走的临时工"，队友是"入职长期并肩干的同事"。**

---

## 六、动手实验

1. **触发一次子 Agent**：跑 `python main.py`，输入 `用 Explore 子 agent 调研一下 utils 目录里各个文件都是干嘛的`。观察 `atlas.log` 里出现 `subagent started: type=Explore ...` 和一堆 `[sub] call #N`，最后 `subagent finished`。注意主 Agent 的最终回复里只有摘要，没有那几十个文件的原文。

2. **对比两种类型的工具集**：读 `subagent.py:86`（基础只读工具）和 `subagent.py:130`（写工具追加）。数一数 Explore 有几个工具、general-purpose 多了哪几个。

3. **找不同**：把子 Agent 的内循环（`subagent.py:231`）和主 Agent 的 `agent_loop`（`main_agent.py:198`）并排看，列出子 Agent **少了**哪些机制，再回到第 03 节的表格对答案。理解"为什么短任务可以砍掉这些"。

---

## 七、小结

- 子 Agent 解决**上下文隔离**：脏活的中间信息留在子 Agent，主 Agent 只收一段摘要。
- 主 Agent 靠调 `task` 工具派子 Agent，`agent_type` 决定权限：**Explore 只读**、**general-purpose 读写**。
- 子 Agent 有**独立的工具表和 handler**，不复用 ToolDispatcher——加工具要记得两边同步。
- 子 Agent 的内循环是主循环的**精简版**：保留循环骨架和重复/无进展检测，砍掉预算、压缩、收件箱（因为它是短任务）。
- 收尾时把整个过程浓缩成一个字符串 `outcome` 返回，成为主 Agent 眼里的一条 tool_result。

**如果没有子 Agent 会怎样？** 每个大调研都会把主 Agent 的上下文撑爆，几轮下来就触发压缩、丢失细节。子 Agent 是 Agent"分而治之"处理复杂任务的基本功——把大问题切成能独立完成、只回结论的小块。

下一篇：主 Agent 怎么管理"我接下来要做哪几步"？这就是**待办与任务**——两套并存的规划工具。

---

**上一篇 → [04 · 四道闸门](04-四道闸门-循环防护.md)** ｜ **下一篇 → [06 · 待办与任务](06-待办与任务.md)**
