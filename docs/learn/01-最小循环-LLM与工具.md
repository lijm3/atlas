# 01 · 最小循环：LLM 与工具

> **一句话定位**：Agent 的心脏是一个 `while` 循环，反复做「问模型 → 执行工具 → 把结果喂回模型」，直到模型不再要求工具为止。这一篇拆的就是这颗心脏——`agent_loop`。

对应源码：`agents/main_agent.py` 的 `agent_loop` 方法（`main_agent.py:198`）。

---

## 一、生活类比：不能动手的顾问 + 秘书

回忆第 00 篇的比喻。LLM 是个聪明但**只能动嘴**的顾问，Agent 是替他动手的秘书。他们的协作节奏是固定的：

```
    ┌─────────────────────────────────────────┐
    │                                         │
    ▼                                         │
 秘书把"目前的对话记录"念给顾问听                  │
    │                                         │
    ▼                                         │
 顾问回一句话，只有两种可能：                      │
    ├── (A) "我要用某个工具"（比如读文件）  ───────┤ 秘书去执行工具，
    │                                         │ 把结果记进对话，回到开头
    │                                         │
    └── (B) "这是最终答案"           ───────────► 秘书念给用户，结束
```

关键点：**顾问每次开口，秘书都要判断这是"要动手"还是"给答案"**。这个判断，在代码里就是看模型返回的 `stop_reason` 字段是不是 `"tool_use"`。

这就是 Agent 领域常说的 **感知（Perception）→ 决策（Decision）→ 行动（Action）** 闭环：

- **感知**：把对话历史 + 工具执行结果发给模型（模型"看到"世界）
- **决策**：模型决定"下一步调哪个工具，还是直接回答"
- **行动**：秘书真正执行那个工具，改变世界（读到文件、跑了命令）

然后行动的结果又变成新的"感知"，转下一圈。

---

## 二、最小版本长什么样

在读 atlas 真实的循环之前，先看一个**剥掉所有防护、只剩骨架**的极简版。真实的 `agent_loop` 就是在这 20 行外面裹了一堆"安全护栏"：

```python
def minimal_agent_loop(messages):
    while True:
        # ① 问模型：把历史 + 工具清单发过去
        response = llm.create_message(
            messages=messages,
            tools=tool_dispatcher.get_tools(),   # 告诉模型有哪些工具可用
        )
        # 把模型的回复记进历史
        messages.append({"role": "assistant", "content": response["content"]})

        # ② 判断：模型还想用工具吗？
        if response["stop_reason"] != "tool_use":
            return messages          # 不想了 → 这是最终答案，退出

        # ③ 模型想用工具 → 逐个执行
        results = []
        for block in response["content"]:
            if block["type"] == "tool_use":
                handler = tool_dispatcher.get_handler(block["name"])
                output = handler(**block["input"])       # 真正执行工具
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block["id"],
                    "content": str(output),
                })
        # ④ 把工具结果喂回历史，转下一圈
        messages.append({"role": "user", "content": results})
```

**这 20 行，就是一个能用的 Agent 的全部本质。** 记住这四步：① 问模型 → ② 判断 stop_reason → ③ 执行工具 → ④ 喂回结果。atlas 里的所有复杂度，都是往这四步之间插入各种保护和增强。

---

## 三、真实代码走读

现在打开 `agents/main_agent.py`，对照真实的 `agent_loop`。它比上面的最小版长很多，但骨架一模一样。我们只挑主干看。

### 3.1 循环开始前：初始化计数器（`main_agent.py:208`）

```python
rounds = 0                    # 转了几圈
total_tool_calls = 0          # 一共调了几次工具
budget_controller = BudgetController(WALL_CLOCK_TIMEOUT, TOKEN_BUDGET)  # 预算/超时看门狗
# 重置循环检测器（详见第 04 篇）
self.loop_detector = LoopDetector(...)
self.progress_tracker = ProgressTracker(...)
```

为什么要这些计数器？因为真实的模型偶尔会抽风——反复调同一个工具、或者转几十圈也不给答案。这些计数器是**第 04 篇"四道闸门"**的基础。本篇先跳过它们的细节，只看主干。

### 3.2 进入 `while True`，每圈先过闸门（`main_agent.py:231`）

```python
while True:
    rounds += 1
    if rounds > MAX_AGENT_ROUNDS:        # 闸门1：转太多圈了，强制收尾
        return self._force_conclusion(messages, "Maximum rounds reached ...")
    if total_tool_calls >= MAX_TOOL_CALLS:  # 闸门1：工具调太多次了
        return self._force_conclusion(messages, "Maximum tool calls reached ...")
    timeout, timeout_msg = budget_controller.check_timeout()  # 闸门2：超时
    if timeout:
        return self._force_conclusion(messages, timeout_msg)
```

对应最小版里没有的部分。`_force_conclusion` 的意思是"别再调工具了，赶紧根据现有信息给个总结"——这是 Agent 的**兜底容错**（第 11 篇细讲）。

### 3.3 预处理：喂给模型之前先"整理桌面"（`main_agent.py:248`）

```python
    self._preprocess(messages)     # 压缩旧历史、收后台通知、收队友来信
```

展开 `_preprocess`（`main_agent.py:364`），它做三件事：

```python
def _preprocess(self, messages):
    self._compress(messages)                    # 1. 历史太长就压缩（第 11 篇）
    notifs = self.bg_mgr.drain()                # 2. 把后台任务的结果捞出来
    if notifs:
        messages.append({"role": "user", "content": f"<background-results>...</background-results>"})
    inbox = self.bus.read_inbox("lead")         # 3. 把队友发来的信捞出来
    if inbox:
        messages.append({"role": "user", "content": f"<inbox>...</inbox>"})
```

通俗说：**在开口问顾问之前，秘书先把最新的邮件、别人的留言都整理好塞进对话记录**，让顾问看到最新情况。这两个来源（后台通知、队友收件箱）分别在第 10 篇展开。

### 3.4 调 LLM（`main_agent.py:262`）

```python
    response = self._call_llm(messages)
```

`_call_llm`（`main_agent.py:390`）就是把三样东西发给模型：

```python
return self.client.create_message(
    messages=messages,                       # 对话历史
    system=self._effective_system_prompt(),  # 系统提示词（第 08 篇）
    tools=self.tool_dispatcher.get_tools(),  # 可用工具清单（第 02 篇）
    max_tokens=8000,
    ...
)
```

这三样——**历史、系统提示、工具清单**——就是模型做决策的全部依据。记住它们，后面很多篇都在讲"如何组装这三样东西"。

### 3.5 把模型回复记进历史 + 空响应兜底（`main_agent.py:269`）

```python
    messages.append({"role": "assistant", "content": response["content"]})

    # 空响应兜底：网关偶尔返回空内容，避免用户看到"无回应"
    if not response["content"] and response["stop_reason"] != "tool_use":
        messages.pop()                     # 撤掉那条空回复
        if empty_retries < MAX_EMPTY_RETRIES:
            empty_retries += 1
            messages.append({"role": "user", "content": "<empty-response-recovery>..."})
            continue                       # 注入一句"请重新作答"再试
```

这是一个真实世界才会遇到的坑：**第三方网关偶尔会返回空内容**。最小版不会处理，真实版必须兜底，否则用户在终端里看到 Agent"卡住不说话"。这也是一种 Error Recovery（第 11 篇）。

### 3.6 判断 stop_reason：要不要退出（`main_agent.py:303`）

```python
    # 不再调用工具 → 退出循环，这就是最终答案
    if response["stop_reason"] != "tool_use":
        final_stop_reason = response["stop_reason"] or "end_turn"
        return messages
```

**这就是最小版里的第 ② 步，一字不差的逻辑。** 顾问说"这是最终答案"（stop_reason 不是 tool_use），秘书就收工。

### 3.7 执行工具（`main_agent.py:307` 起）

```python
    # 把模型这轮想调用的工具挑出来
    tool_calls = [b for b in response["content"] if b["type"] == "tool_use"]

    # 一堆闸门检查（本轮工具数超限？重复调用？——第 04 篇）
    if len(tool_calls) > MAX_TOOL_CALLS_PER_ROUND:
        return self._force_conclusion(messages, "Too many tool calls in one round ...")
    for tool_call in tool_calls:
        if self.loop_detector.add_call(tool_call["name"], tool_call["input"]):
            return self._force_conclusion(messages, f"Loop detected ...")

    # 真正执行
    results, used_todo, manual_compress = self._execute_tools(response, rounds)
    total_tool_calls += len(tool_calls)
```

`_execute_tools`（`main_agent.py:408`）是"秘书动手"的地方——它遍历每个工具调用，过一遍权限和钩子（第 03、09 篇），真正调用 handler，把结果打包成 `tool_result`。第 02 篇会细看它。

### 3.8 喂回结果，转下一圈（`main_agent.py:349`）

```python
    messages.append({"role": "user", "content": results})
    # 回到 while 顶部，转下一圈
```

注意一个反直觉的细节：**工具执行结果是以 `"role": "user"` 的身份塞回历史的**。因为在 Anthropic Messages 协议里，`tool_result` 必须由 user 角色携带——相当于秘书扮演"用户"，把工具输出念给顾问听。

---

## 四、把真实循环和最小版对上号

| 最小版步骤 | 真实 `agent_loop` 位置 | 真实版多做了什么 |
|-----------|----------------------|-----------------|
| 循环开始 | `main_agent.py:231` | 加了 4 道闸门检查 |
| ① 问模型 | `main_agent.py:262` | 前面加了预处理（压缩/收信） |
| （记回复） | `main_agent.py:269` | 加了空响应兜底重试 |
| ② 判断 stop_reason | `main_agent.py:303` | 一致 |
| ③ 执行工具 | `main_agent.py:333` | 过权限、钩子、循环检测 |
| ④ 喂回结果 | `main_agent.py:349` | 加了 todo 提醒、手动压缩 |

**看，骨架完全一样。** 学 Agent 最怕被真实代码里的护栏淹没，只要抓住"问模型→判断→执行→喂回"这条主干，剩下的都是往主干上挂的配件。

---

## 五、动手实验

1. **看心跳日志**：跑 `python main.py`，输入 `读一下 README.md 的前 5 行`。然后打开 `atlas.log`，你会看到类似：
   ```
   [llm] call #1 ... stop=tool_use          ← 第 1 圈：模型要调工具
   > read_file: ...                          ← 秘书执行了 read_file
   [llm] call #2 ... stop=end_turn           ← 第 2 圈：模型给出最终答案，退出
   ```
   这就是 `agent_loop` 转了 2 圈。

2. **数一数转了几圈**：给它一个需要多步的任务，比如 `先列出 tools 目录的文件，再读其中最小的那个`。观察日志里 `[llm] call #N` 涨到几，这个 N 就是 `rounds`。

3. **改代码验证退出条件**：把 `config/settings.py` 里的 `MAX_AGENT_ROUNDS` 临时改成 `1`，再跑一个需要多步的任务。你会看到它第 1 圈后就被闸门 `_force_conclusion` 强制收尾了——这直接印证了 3.2 节的逻辑。（实验完记得改回去。）

---

## 六、小结

- Agent 的本质是一个循环：**问模型 → 判断是否要工具 → 执行工具 → 喂回结果**，直到 `stop_reason != "tool_use"`。
- 模型做决策只依赖三样东西：**对话历史、system prompt、工具清单**。
- 真实的 `agent_loop` = 这个最小循环 + 一圈护栏（闸门、预处理、空响应兜底）。
- 工具结果以 `role: user` 的身份塞回历史，这是 Anthropic 协议的要求。

**如果没有这个循环会怎样？** 你就只有一个"文字接龙机器"：它能告诉你"应该去读 config.py"，但永远读不到，因为没人替它动手。循环 + 工具，才让"嘴"长出了"手脚"。

下一篇我们看这些"手脚"——工具——到底是怎么定义、怎么被模型看见、怎么被执行的。

---

**上一篇 → [00 · 总览与架构地图](00-总览与架构地图.md)** ｜ **下一篇 → [02 · 工具的定义与使用](02-工具的定义与使用.md)**
