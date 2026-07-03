# 11 · 上下文压缩与容错

> **一句话定位**：对话会越滚越长——几十轮工具调用后，历史可能有几十万字，超出模型的上下文窗口，还越来越贵。同时模型偶尔会抽风、网关偶尔会抽风。这一篇讲 atlas 如何**压缩记忆**（省 context）和**从各种意外中恢复**（Error Recovery），把散落在前面各篇的容错设计收个尾。

对应源码：`utils/compression.py`（两级压缩）、`agents/main_agent.py`（空响应重试、`_force_conclusion`）。

---

## 一、生活类比：整理越堆越满的办公桌

Agent 的"对话历史"就像一张办公桌，每轮对话都往上堆文件（工具结果、模型回复）。桌子（上下文窗口）是有限的，堆满了就没法工作。怎么办？两级整理：

```
   桌子快满了……
        │
   ┌────▼──────────────────────────────────┐
   │ 轻度整理（微压缩 microcompact）           │  把很久以前的旧草稿
   │  "旧文件用不到了，抽走内容留个便签"        │  换成一张"[已清理]"的便签
   │   每轮都做，无损伤主线                      │
   └────┬──────────────────────────────────┘
        │ 还是太满？
   ┌────▼──────────────────────────────────┐
   │ 大扫除（自动压缩 auto_compact）           │  把整桌文件读一遍，
   │  "把这一大摞总结成一页纪要，原件归档"      │  写成一页摘要，原件存进抽屉
   │   超过阈值才做，代价是丢细节                │
   └───────────────────────────────────────┘
```

两级的区别是**代价**：微压缩每轮都做、几乎无损（只清旧工具结果）；自动压缩偶尔做、会损失细节（把历史摘成一段话），所以只在真的快爆了才触发。

---

## 二、第一级：微压缩（microcompact）

`microcompact`（`compression.py:61`）解决一个观察：**旧的工具结果，模型基本不会再回头看**。比如 20 轮前读的某个文件全文，现在早没用了，但它还占着上下文。微压缩就把这些旧结果的内容"掏空"，只留个占位符。

```python
def microcompact(messages):
    # 收集所有 tool_result
    indices = [...所有 tool_result 块...]
    # 除了最近 3 个，其余内容 > 100 字的，替换成 [cleared]
    if len(indices) > 3:
        for part in indices[:-3]:
            if isinstance(part.get("content"), str) and len(part["content"]) > 100:
                part["content"] = "[cleared]"       # ★ 掏空旧工具结果
```

几个要点：

- **保留最近 3 个**（`indices[:-3]`）：最近的工具结果还可能有用，不动。只清更早的。
- **原地修改**：直接改 `messages` 里的内容，不重建列表。
- **无损主线**：它只清"工具结果"（可以再查的东西），不动模型的推理和结论。所以每轮都能安全跑，代价极低。

它还会清理旧图片（`compression.py:90`）——图片占 token 极多，只保留最近 2 张，其余换成文字描述。

回忆第 01 篇 3.3 节：`_preprocess` 每轮都调 `_compress`，而 `_compress`（`main_agent.py:380`）第一步就是 `microcompact`。**所以微压缩是每轮循环的例行公事**，默默地把桌面上的旧草稿收走。

---

## 三、第二级：自动压缩（auto_compact）

当微压缩也扛不住、token 估算超过阈值（`TOKEN_THRESHOLD`，默认 10 万），就触发大扫除。看 `_compress`（`main_agent.py:385`）：

```python
if estimate_tokens(messages) > TOKEN_THRESHOLD:
    messages[:] = auto_compact(messages)      # 整段历史 → 一段摘要
```

`auto_compact`（`compression.py:106`）做三件事，但**每件都带兜底**——因为压缩本身是"救命机制"，它自己绝不能变成新的故障源。这是本篇最重要的容错思想。

### 步骤 1：先把完整历史存档（`compression.py:138`）

```python
path = TRANSCRIPT_DIR / f"transcript_{int(time.time())}.jsonl"
try:
    with open(path, "w", encoding="utf-8") as f:
        for msg in messages:
            f.write(json.dumps(msg, ...) + "\n")
except OSError as e:
    log.warning("transcript save failed: %s", e)   # ★ 存档失败也不中断，继续压缩
    path = None
```

压缩是**有损**的（要丢细节），所以压缩前先把完整历史落盘到 `.transcripts/`。万一以后需要追溯"到底发生了什么"，原件还在。**注意：存档失败只是 warning，不抛异常**——存档是锦上添花，不能因为磁盘满了就让整个 Agent 崩。

### 步骤 2：让 LLM 把历史总结成摘要（`compression.py:152`）

```python
try:
    resp = client.create_message(
        messages=[{"role": "user", "content": f"Summarize for continuity:\n{conv_text}"}],
        max_tokens=2000
    )
    summary = "".join(...).strip()
except Exception as e:
    log.warning("LLM summarize failed: %s; falling back to truncation", e)  # ★ 摘要失败 → 走兜底
```

调模型自己给自己的历史写一段"便于继续工作的摘要"。但网关可能挂、可能超时——所以也包在 try/except 里。

### 步骤 3：兜底——摘要失败就截断保留（`compression.py:169`）

这是容错的精髓。如果上一步摘要没成功（返回空），**不能就这么让对话没法继续**，于是退而求其次：

```python
if not summary:
    # 保留最后 6 条原始消息（覆盖最近一次工具调用对），保证对话能继续
    tail = messages[-6:] if len(messages) > 6 else list(messages)
    prefix = f"[Compressed. Transcript: {path}]\n(summary unavailable, kept last {len(tail)} messages)"
    return [{"role": "user", "content": prefix}, *tail]
```

源码注释（`compression.py:170`）说得很直白：**"比'什么都没有'或'无限重试'都更可靠——再差也比死循环强。"** 这句话是理解 Agent 容错哲学的钥匙：**永远有一个"虽然不完美但能让流程继续"的退路，而不是卡死或崩溃。**

正常情况下（摘要成功），返回的就是一条浓缩消息（`compression.py:179`）：

```python
return [{"role": "user", "content": f"[Compressed. Transcript: {path}]\n{summary}"}]
```

整个几十轮的历史，被压缩成了这一条。桌面清空了，但纪要还在，还能继续干活。

---

## 四、把散落各篇的容错收个网

"从错误中恢复（Error Recovery）"不是单独一个模块，而是**贯穿全项目的设计习惯**。前面各篇其实都出现过，这里汇总成一张网：

| 容错设计 | 应对什么意外 | 在哪 | 篇章 |
|---------|------------|------|------|
| **工具 try/except** | 工具报错（文件不存在、命令失败）| `_execute_tools` | 第 02 篇 |
| **四道闸门** | 模型死循环、空转、超预算 | `loop_control.py` | 第 04 篇 |
| **`_force_conclusion`** | 撞闸门后如何优雅收尾 | `main_agent.py:600` | 第 04 篇 |
| **空响应重试** | 网关返回空内容 | `agent_loop` | 第 01 篇 |
| **两级压缩** | 上下文爆炸 | `compression.py` | 本篇 |
| **压缩三层兜底** | 存档失败 / 摘要失败 | `auto_compact` | 本篇 |
| **钩子失败隔离** | 外部钩子脚本崩溃 | `run_hooks` | 第 09 篇 |
| **队友状态兜底** | 后台线程静默死亡 | `_loop` try/finally | 第 10 篇 |
| **身份重注入** | 压缩后角色漂移 | `teammate_manager` | 第 10 篇 |

盯着这张表看，你会发现一条**共同的哲学**：

> **承认一切都会出错，并为每种出错准备好"降级但能继续"的退路。**

- 工具会失败 → 错误变成结果喂回模型，让模型自己想办法。
- 模型会抽风 → 闸门叫停 + 强制收尾。
- 网关会抽风 → 空响应重试 + 摘要失败截断兜底。
- 上下文会爆 → 压缩，压缩失败还有截断。
- 外部脚本会崩 → 隔离，最坏就是钩子不生效。
- 后台线程会悄悄死 → finally 保证状态一致。

**没有任何一个意外能让整个 Agent 崩溃或卡死**——这就是一个"能放心长期运行"的 Agent 和一个"demo 跑跑就好"的 Agent 的根本区别。

---

## 五、再看一眼 `_force_conclusion`（容错的代表作）

第 04 篇讲过它，放到"容错"视角再品一次（`main_agent.py:600`）。它是"模型跑偏"这个意外的恢复手段，浓缩了两个容错智慧：

```python
final_response = self.client.create_message(
    messages=[*messages, guardrail_msg],   # 临时拼一句"停止用工具，给总结"
    tools=None,                            # ★① 不给工具 → 从机制上保证能收住
    max_tokens=1200,
)
messages.append({"role": "assistant", "content": final_response["content"]})
```

① **用机制保证恢复，而不是靠请求模型配合**：`tools=None` 让模型物理上没法再调工具，比"求它别调了"可靠得多。② **恢复动作不留后遗症**：guardrail 提示是临时拼接的，不写进历史（第 04 篇 6 节讲过），避免污染下一轮。

**好的容错，是"结构上让坏事不可能发生"，而不是"提醒对方别做坏事"。** 这个思路和第 03 篇 safe_path 的"resolve 后比较绝对路径"、第 06 篇的"原子认领"一脉相承。

---

## 六、动手实验

1. **看微压缩**：跑一个会产生很多工具调用的任务（比如让它逐个读 tools 目录下所有文件）。跑够几轮后，如果能 dump `messages`，你会看到较早的 `tool_result` 内容变成了 `[cleared]`。

2. **触发自动压缩**：把 `config/settings.py` 的 `TOKEN_THRESHOLD` 临时调得很小（比如 2000），随便对话几轮。看 `atlas.log` 出现 `[auto-compact triggered]`，再看 `.transcripts/` 目录里多出一个 `transcript_*.jsonl` 存档。（实验完改回。）

3. **手动压缩**：用第 00 篇提到的 `/compact` 命令，手动对当前历史跑一次压缩，直观感受"一大段历史变成一条摘要"。

4. **读兜底注释**：认真读 `compression.py:170` 那段"再差也比死循环强"的注释。这是全项目容错哲学最精炼的一句话。

---

## 七、小结

- 上下文会越滚越长，atlas 用**两级压缩**应对：**微压缩**（每轮、几乎无损、清旧工具结果）+ **自动压缩**（超阈值才做、有损、把历史摘成一段）。
- 自动压缩带**三层兜底**：先存档完整历史（失败只警告）→ 调 LLM 摘要（失败走截断）→ 截断保留最后 6 条（保证对话一定能继续）。核心信念："再差也比死循环强"。
- **Error Recovery 不是一个模块，是一种习惯**：工具、模型、网关、上下文、钩子、线程——每一处可能出错的地方都配了"降级但能继续"的退路。
- 好的容错是**用机制保证**（`tools=None`、原子操作、safe_path），而非请求对方配合。

**如果没有压缩和容错会怎样？** 对话几十轮就撞上下文上限直接报错；模型一次抽风就卡死；网关一次抖动就崩溃。压缩让 Agent 能"长跑"，容错让它能"扛住颠簸"——这两样是 Agent 从"演示玩具"迈向"可靠工具"的最后一公里。

---

## 全系列回顾

到这里，12 篇走完了。回头看，一个"会用工具的 AI"是这样一层层搭起来的：

```
   最底层：一个 while 循环（01）—— 问模型、执行工具、喂回结果
      +  工具系统（02）—— 让模型长出手脚
      +  权限与安全（03）—— 给手脚绑上安全绳
      +  四道闸门（04）—— 防止抽风
      +  子 Agent（05）/ 队友（10）—— 分而治之、并行协作
      +  待办与任务（06）—— 会规划
      +  Skills（07）—— 按需取知识
      +  System Prompt / 角色（08）—— 定义人格与边界
      +  钩子（09）—— 不改源码就能扩展
      +  压缩与容错（11）—— 能长跑、扛颠簸
   ─────────────────────────────────────────
   =  一个能放心用的 Agent
```

如果你能把第 01 篇那 20 行最小循环默写出来、并说清楚其余每一篇是"往这个循环的哪一步、为解决什么问题而挂上去的配件"，你就真正读懂 atlas 了——也就读懂了绝大多数现代 Agent 的骨架。

---

**上一篇 → [10 · 规划与协调：队友](10-规划与协调-队友.md)** ｜ **回到 → [00 · 总览与架构地图](00-总览与架构地图.md)**
