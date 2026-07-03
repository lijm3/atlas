# Anthropic Messages 协议 与 OpenAI Chat Completions 协议 详细对比

> 本文对比 **Anthropic Messages API**（`POST /v1/messages`）与 **OpenAI Chat Completions API**（`POST /v1/chat/completions`）两套 HTTP 协议在请求/响应结构、认证、工具调用、流式、推理等维度的差异。
>
> 与本项目的关系：atlas 的 `core/llm_client.py` 直接对接 **Anthropic Messages 协议**（面向兼容该协议的第三方网关），自实现了 SSE 解析。理解两套协议差异，有助于判断网关兼容性、排查乱码/分片/工具入参等坑（详见 CLAUDE.md §1）。

---

## 0. 速查总览

| 维度 | Anthropic Messages | OpenAI Chat Completions |
|------|--------------------|--------------------------|
| 端点 | `POST /v1/messages` | `POST /v1/chat/completions` |
| 认证头 | `x-api-key: <key>` + `anthropic-version` | `Authorization: Bearer <key>` |
| 版本控制 | 必填 `anthropic-version: 2023-06-01` 头 | 无（靠模型名/URL 路径区分） |
| system 提示 | **顶层独立 `system` 字段** | `messages[]` 里 `role:"system"`（或 `developer`） |
| 消息内容 | `content` 是**块数组**（text/image/tool_use…） | `content` 是**字符串**或块数组 |
| `max_tokens` | **必填** | 可选（`max_completion_tokens`） |
| 多轮状态 | 无状态，每次发全量 history | 无状态（同），另有 Responses API 可存状态 |
| 工具调用 | `tool_use` / `tool_result` 内容块 | `tool_calls` / `role:"tool"` 消息 |
| 工具入参字段 | `input`（对象） | `arguments`（**JSON 字符串**） |
| 结束原因 | `stop_reason`（`end_turn`/`tool_use`…） | `finish_reason`（`stop`/`tool_calls`…） |
| 流式协议 | SSE，**多种语义化事件类型** | SSE，统一 `chat.completion.chunk` + `delta` |
| 流式结束标记 | `message_stop` 事件 | `data: [DONE]` |
| token 字段 | `input_tokens` / `output_tokens` | `prompt_tokens` / `completion_tokens` |
| 响应外层 | 直接是 message 对象 | `choices[]` 数组包裹 |
| 推理/思考 | `thinking` 内容块（adaptive） | `reasoning`（o 系列，内容不返回明文） |

---

## 1. 端点与认证

### Anthropic

```http
POST https://api.anthropic.com/v1/messages
x-api-key: sk-ant-...
anthropic-version: 2023-06-01
content-type: application/json
```

- 认证走 **`x-api-key`** 头（OAuth 场景才用 `Authorization: Bearer` + `anthropic-beta: oauth-...`）。
- **`anthropic-version` 头必填**，是协议版本号，不是模型版本。
- Beta 特性通过 `anthropic-beta: <feature>` 头开启（如 `files-api-2025-04-14`）。

> atlas 的做法（见 CLAUDE.md）：把 `ANTHROPIC_AUTH_TOKEN` **同时**注入 `Authorization: Bearer` 与 `x-api-key`，兼容不同网关。

### OpenAI

```http
POST https://api.openai.com/v1/chat/completions
Authorization: Bearer sk-...
content-type: application/json
```

- 认证走 **`Authorization: Bearer`** 头。
- 无协议版本头；模型能力由 `model` 字段决定。
- 组织/项目用 `OpenAI-Organization` / `OpenAI-Project` 头。

---

## 2. 请求体结构

### 2.1 最简请求对照

**Anthropic：**
```json
{
  "model": "claude-opus-4-8",
  "max_tokens": 1024,
  "system": "你是一个有帮助的助手。",
  "messages": [
    { "role": "user", "content": "法国的首都是？" }
  ]
}
```

**OpenAI：**
```json
{
  "model": "gpt-4o",
  "messages": [
    { "role": "system", "content": "你是一个有帮助的助手。" },
    { "role": "user", "content": "法国的首都是？" }
  ]
}
```

### 2.2 关键差异

| 项 | Anthropic | OpenAI |
|----|-----------|--------|
| **system** | 顶层 `system` 字段（字符串或 text 块数组），**不在** `messages` 里 | 作为 `messages[0]`，`role:"system"`（新模型推荐 `developer`） |
| **max_tokens** | **必填**，否则 400 | 可选；新字段 `max_completion_tokens`，旧 `max_tokens` 仍兼容 |
| **首条消息** | 必须 `role:"user"` | 无硬性要求（system 在前即可） |
| **同角色连发** | 允许，API 自动合并为一轮 | 一般也允许 |
| **角色集合** | `user` / `assistant`（+ 中途 `system` beta） | `system`/`developer` / `user` / `assistant` / `tool` |

---

## 3. 消息内容结构（核心差异）

这是两套协议**最本质**的区别。

### Anthropic：content 永远是「内容块数组」语义

`content` 可以是字符串（语法糖）或**块数组**，每个块有 `type`：

```json
{
  "role": "user",
  "content": [
    { "type": "text", "text": "这张图里有什么？" },
    {
      "type": "image",
      "source": { "type": "base64", "media_type": "image/png", "data": "iVBOR..." }
    }
  ]
}
```

assistant 回复的 `content` 也是块数组，可能混合 `text` / `thinking` / `tool_use`：

```json
{
  "role": "assistant",
  "content": [
    { "type": "text", "text": "我来查一下天气。" },
    { "type": "tool_use", "id": "toolu_01", "name": "get_weather", "input": { "city": "Paris" } }
  ]
}
```

> 块类型：`text` / `image` / `document` / `thinking` / `tool_use` / `tool_result` / `server_tool_use` 等。

### OpenAI：content 以字符串为主，多模态时才用数组

```json
{
  "role": "user",
  "content": [
    { "type": "text", "text": "这张图里有什么？" },
    { "type": "image_url", "image_url": { "url": "data:image/png;base64,iVBOR..." } }
  ]
}
```

- 纯文本时 `content` 就是字符串。
- 工具调用**不放在 content 里**，而是 assistant 消息的**独立 `tool_calls` 字段**（见 §5）。
- 图片用 `image_url`（可传 `data:` URI 或 http URL），Anthropic 用 `source.type=base64|url`。

---

## 4. 多模态对照

| 能力 | Anthropic | OpenAI |
|------|-----------|--------|
| 图片（base64） | `{type:"image", source:{type:"base64", media_type, data}}` | `{type:"image_url", image_url:{url:"data:image/png;base64,..."}}` |
| 图片（URL） | `{type:"image", source:{type:"url", url}}` | `{type:"image_url", image_url:{url}}` |
| PDF/文档 | `{type:"document", source:{...}}`，支持 citations | 通过 Files API + `file` 类型，或外部解析 |
| 文件复用 | Files API：`source:{type:"file", file_id}` | Files API：`file_id` |

---

## 5. 工具调用 / Function Calling（高频差异）

### 5.1 工具定义

**Anthropic**（`input_schema`）：
```json
{
  "tools": [{
    "name": "get_weather",
    "description": "查询城市天气",
    "input_schema": {
      "type": "object",
      "properties": { "city": { "type": "string" } },
      "required": ["city"]
    }
  }]
}
```

**OpenAI**（外层包 `function`，schema 字段叫 `parameters`）：
```json
{
  "tools": [{
    "type": "function",
    "function": {
      "name": "get_weather",
      "description": "查询城市天气",
      "parameters": {
        "type": "object",
        "properties": { "city": { "type": "string" } },
        "required": ["city"]
      }
    }
  }]
}
```

### 5.2 强制工具选择

| 含义 | Anthropic `tool_choice` | OpenAI `tool_choice` |
|------|--------------------------|------------------------|
| 自动 | `{"type":"auto"}` | `"auto"` |
| 必须用某个工具 | `{"type":"any"}` | `"required"` |
| 指定工具 | `{"type":"tool","name":"x"}` | `{"type":"function","function":{"name":"x"}}` |
| 禁用 | `{"type":"none"}` | `"none"` |
| 禁并行 | `disable_parallel_tool_use:true` | `parallel_tool_calls:false` |

### 5.3 模型发起调用时的响应

**Anthropic** — 调用是 content 里的 `tool_use` 块，入参 `input` 是**已解析对象**：
```json
{
  "stop_reason": "tool_use",
  "content": [
    { "type": "tool_use", "id": "toolu_01", "name": "get_weather", "input": { "city": "Paris" } }
  ]
}
```

**OpenAI** — 调用在 assistant 消息的 `tool_calls`，入参 `arguments` 是 **JSON 字符串**（需自行 `JSON.parse`）：
```json
{
  "finish_reason": "tool_calls",
  "message": {
    "role": "assistant",
    "tool_calls": [
      { "id": "call_01", "type": "function",
        "function": { "name": "get_weather", "arguments": "{\"city\":\"Paris\"}" } }
    ]
  }
}
```

> 坑：Anthropic 的 `input` 直接是对象（流式时分片传 `input_json_delta`，结束时合并 `json.loads` —— 见 CLAUDE.md §1）；OpenAI 的 `arguments` 始终是字符串，**务必解析而非字符串匹配**。

### 5.4 回传工具结果

**Anthropic** — 作为 **user 消息**里的 `tool_result` 块，靠 `tool_use_id` 关联：
```json
{
  "role": "user",
  "content": [
    { "type": "tool_result", "tool_use_id": "toolu_01", "content": "巴黎 18°C 晴" }
  ]
}
```
错误时加 `"is_error": true`。

**OpenAI** — 作为**独立的 `role:"tool"` 消息**，靠 `tool_call_id` 关联：
```json
{ "role": "tool", "tool_call_id": "call_01", "content": "巴黎 18°C 晴" }
```

| 项 | Anthropic | OpenAI |
|----|-----------|--------|
| 结果载体 | `user` 消息内的 `tool_result` 块 | 独立 `role:"tool"` 消息 |
| 关联字段 | `tool_use_id` | `tool_call_id` |
| 错误标记 | `is_error: true` | 无专用字段，靠 content 文本 |
| 多结果 | 一个 user 消息塞多个 `tool_result` 块 | 多条 `role:"tool"` 消息 |

---

## 6. 响应结构对照

### Anthropic：响应**直接是 message 对象**

```json
{
  "id": "msg_01...",
  "type": "message",
  "role": "assistant",
  "model": "claude-opus-4-8",
  "content": [ { "type": "text", "text": "巴黎。" } ],
  "stop_reason": "end_turn",
  "stop_sequence": null,
  "usage": { "input_tokens": 12, "output_tokens": 5 }
}
```

### OpenAI：响应用 **`choices[]` 数组包裹**

```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "model": "gpt-4o",
  "choices": [
    {
      "index": 0,
      "message": { "role": "assistant", "content": "巴黎。" },
      "finish_reason": "stop"
    }
  ],
  "usage": { "prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17 }
}
```

### 结束原因映射

| 含义 | Anthropic `stop_reason` | OpenAI `finish_reason` |
|------|--------------------------|--------------------------|
| 正常结束 | `end_turn` | `stop` |
| 达到长度上限 | `max_tokens` | `length` |
| 命中停止序列 | `stop_sequence` | `stop` |
| 要调用工具 | `tool_use` | `tool_calls` |
| 内容被过滤/拒绝 | `refusal`（+ `stop_details`） | `content_filter` |
| 暂停（可续） | `pause_turn` | —（无对应） |

### token 用量字段

| Anthropic | OpenAI |
|-----------|--------|
| `usage.input_tokens` | `usage.prompt_tokens` |
| `usage.output_tokens` | `usage.completion_tokens` |
| `usage.cache_read_input_tokens` | `usage.prompt_tokens_details.cached_tokens` |
| `usage.cache_creation_input_tokens` | —（无写缓存计费概念） |
| —（无 total，需自加） | `usage.total_tokens` |

---

## 7. 流式（SSE）对照（实现 llm_client 时的重点）

两者都用 SSE（`text/event-stream`），但**事件语义差异很大**。

### Anthropic：多种语义化事件类型

事件序列：
```
message_start          → 含 message 元数据（含初始 usage）
content_block_start    → 某个 content 块开始（text / thinking / tool_use）
content_block_delta    → 增量：text_delta / thinking_delta / input_json_delta
content_block_stop     → 该块结束
message_delta          → 顶层增量：stop_reason、累计 usage
message_stop           → 整条消息结束（结束标志）
```

示例片段：
```
event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"巴"}}
```

要点：
- 工具入参以 `input_json_delta` **分片**传入，需在 `content_block_stop` 时把缓冲拼接 `json.loads`。
- 结束靠 `message_stop` 事件，**不是** `[DONE]`。
- 需按 `content[]` 与 `stop_reason` 累积，得到与非流式**结构等价**的 dict（atlas `_consume_stream` 正是这么做的）。

### OpenAI：统一 chunk + delta

事件序列：每个 chunk 都是 `chat.completion.chunk`，`choices[].delta` 携带增量；末尾发 `data: [DONE]`。

```
data: {"choices":[{"index":0,"delta":{"content":"巴"},"finish_reason":null}]}
data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}
data: [DONE]
```

- 工具调用增量在 `delta.tool_calls[].function.arguments`（字符串逐步拼接）。
- 结束靠 `finish_reason` 非空 + `data: [DONE]` 哨兵。
- 默认 usage 不在流里；需 `stream_options:{"include_usage":true}` 才在末尾补一个 usage chunk。

### 流式差异小结

| 项 | Anthropic | OpenAI |
|----|-----------|--------|
| 事件类型 | 多种（message/content_block/message_delta…） | 单一 `chat.completion.chunk` |
| 增量定位 | `delta.type` 区分 text/thinking/json | `delta.content` / `delta.tool_calls` |
| 工具入参分片 | `input_json_delta` | `tool_calls[].function.arguments` 字符串拼接 |
| 结束标志 | `message_stop` 事件 | `data: [DONE]` |
| 流内 usage | 默认带（message_start + message_delta） | 需 `include_usage` 才有 |

> ⚠️ atlas 实测坑（CLAUDE.md §1）：很多网关返回 UTF-8 但不带 charset，requests 默认按 ISO-8859-1 解码导致中文乱码，需强制 UTF-8 解码（`_ensure_utf8_response`）。

---

## 8. 推理 / 思考（Reasoning）

| 项 | Anthropic | OpenAI |
|----|-----------|--------|
| 开关 | `thinking:{type:"adaptive"}`（新模型）或 `enabled+budget_tokens`（旧模型） | o 系列自动；`reasoning_effort: low/medium/high` |
| 深度控制 | `output_config.effort: low/medium/high/xhigh/max` | `reasoning_effort` |
| 内容返回 | `thinking` 内容块（`display:"summarized"` 给摘要，默认 `omitted` 空） | 明文 CoT **不返回**，仅 `reasoning_tokens` 计费 |
| 多轮回传 | 同模型续聊需原样回传 thinking 块 | 由 Responses API 侧管理 |

> 注意：Anthropic 新模型（Opus 4.7/4.8、Fable 5）已移除 `budget_tokens`、`temperature`/`top_p`/`top_k`，传了会 400；用 `thinking:{type:"adaptive"}` + `effort` 替代。

---

## 9. 采样参数差异

| 参数 | Anthropic | OpenAI |
|------|-----------|--------|
| 温度 | `temperature`（0–1；新模型已移除） | `temperature`（0–2） |
| top-p | `top_p`（新模型已移除） | `top_p` |
| top-k | `top_k`（新模型已移除） | 无 |
| 停止序列 | `stop_sequences: []` | `stop: []` |
| 惩罚项 | 无 | `frequency_penalty` / `presence_penalty` |
| 随机种子 | 无 | `seed` |
| 输出条数 | 固定 1（无 n） | `n`（多条 choices） |
| 结构化输出 | `output_config.format`（json_schema）/ 工具 `strict` | `response_format:{type:"json_schema",...}` |

> 温度范围不同是迁移高频坑：OpenAI 的 `temperature=1.5` 直接搬到 Anthropic 旧模型会越界。

---

## 10. 错误处理对照

两者都用 HTTP 状态码 + JSON 错误体，但结构不同。

**Anthropic：**
```json
{
  "type": "error",
  "error": { "type": "invalid_request_error", "message": "..." },
  "request_id": "req_..."
}
```

**OpenAI：**
```json
{
  "error": { "message": "...", "type": "invalid_request_error", "code": "...", "param": "..." }
}
```

| 状态码 | 含义 | 是否可重试 |
|--------|------|------------|
| 400 | 请求格式/参数错误 | 否 |
| 401 | 认证失败 | 否 |
| 403 | 无权限 | 否 |
| 404 | 模型/端点不存在 | 否 |
| 413 | 请求体过大 | 否 |
| 429 | 限流 | 是（看 `retry-after`） |
| 500 | 服务端错误 | 是 |
| 529 | 过载（Anthropic 特有） | 是 |

> atlas 实测：网关连发会触发 429 限流（CLAUDE.md 遗留问题）。

---

## 11. 迁移要点（OpenAI ↔ Anthropic 互转清单）

把一个 OpenAI 风格请求改造成 Anthropic Messages：

1. 把 `messages` 里的 `role:"system"` 抽出来，放顶层 `system` 字段。
2. 补上**必填** `max_tokens`。
3. 认证头从 `Authorization: Bearer` 改为 `x-api-key`，加 `anthropic-version`。
4. 工具定义：去掉外层 `function` 包裹，`parameters` 改名 `input_schema`。
5. 工具结果：`role:"tool"` 消息 → user 消息里的 `tool_result` 块，`tool_call_id` → `tool_use_id`。
6. 解析响应：`choices[0].message` → 顶层 message；`finish_reason` → `stop_reason`；token 字段改名。
7. 工具入参：OpenAI 的 `arguments`（字符串）需 `json.loads`；Anthropic 的 `input` 已是对象。
8. 流式：`[DONE]` 哨兵 → `message_stop` 事件；delta 解析逻辑重写为多事件类型。
9. 采样参数：`temperature` 范围 2→1，删 `frequency_penalty`/`presence_penalty`/`seed`/`n`。
10. 强制 UTF-8 解码，防中文乱码。

---

## 12. 一句话总结

- **Anthropic Messages** 把「内容」抽象成统一的**块数组**（text/image/thinking/tool_use/tool_result 一视同仁），system 独立、max_tokens 必填、流式事件语义化、工具入参是对象——结构更规整，适合 agent 场景按块累积与回放。
- **OpenAI Chat Completions** 以**字符串 content + 独立字段**（tool_calls、role:"tool"）为主，choices 数组包裹、流式统一 chunk、工具入参是 JSON 字符串——历史包袱更轻量、生态工具最广。

atlas 选择对接 Anthropic 协议，正是看中其内容块模型与 agent 主循环（tool_use/tool_result 回放、thinking 块）的天然契合。
