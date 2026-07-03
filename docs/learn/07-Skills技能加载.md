# 07 · Skills 技能加载

> **一句话定位**：模型不可能把所有专业知识都塞进 system prompt（太长、太贵、还稀释注意力）。Skills 机制让 Agent **平时只知道"有哪些技能"，需要时才把某份技能的完整内容加载进来**。这是一种"按需取用知识"的懒加载设计。

对应源码：`managers/skill_loader.py`。

---

## 一、生活类比：书架上的手册

想象一个新员工（模型）。你不会让他上岗前背下公司所有的操作手册——那既背不完，真正干活时也想不起来。合理的做法是：

- 给他一张**目录**："书架上有《报销流程》《服务器部署手册》《客诉处理规范》三本手册。"（这个他随时记得）
- 等他真遇到要报销时，再让他**去书架上把《报销流程》整本抽出来读**。

Skills 就是这套机制：

```
   平时（system prompt 里）：
   模型只看到一句话清单——
     "可用技能：
        - deploy: 部署到生产环境的步骤
        - db-migration: 数据库迁移规范"
        （只有名字和一句描述，不占多少 token）
        │
        │ 用户: "帮我部署到生产"
        ▼
   模型: 我需要部署知识 → 调 load_skill(name="deploy")
        │
        ▼
   系统把 deploy 这份技能的【完整内容】塞进对话
        │
        ▼
   模型现在"读到了"详细步骤，照着做
```

**核心价值：省 context**。假设你有 20 份技能文档，每份 2000 字。全塞进 system prompt 是 4 万字，每次调用都得付这个钱、还稀释模型注意力。而 Skills 让平时只有一句句的目录（几百字），真正用到某份时才加载那一份。这叫 **progressive disclosure（渐进式披露）**。

---

## 二、代码走读：SkillLoader

`SkillLoader`（`skill_loader.py:11`）整个类就三件事：**启动时扫描目录建目录**、**给出目录清单**、**按名加载全文**。

### 2.1 启动时：扫描并解析技能文件（`skill_loader.py:20`）

```python
def __init__(self, skills_dir=None):
    self.skills = {}                          # 名字 → {元数据, 正文}
    self.skills_dir = skills_dir or SKILLS_DIR
    if self.skills_dir.exists():
        for f in sorted(self.skills_dir.rglob("SKILL.md")):   # 递归找所有 SKILL.md
            text = f.read_text()
            # 解析开头的 YAML 前置元数据（--- 之间的部分）
            match = re.match(r"^---\n(.*?)\n---\n(.*)", text, re.DOTALL)
            meta, body = {}, text
            if match:
                for line in match.group(1).strip().splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip()] = v.strip()
                body = match.group(2).strip()
            name = meta.get("name", f.parent.name)
            self.skills[name] = {"meta": meta, "body": body}   # 存进目录
```

它约定每份技能是一个 `SKILL.md` 文件，格式是"YAML 头 + 正文"：

```markdown
---
name: deploy
description: 部署到生产环境的完整步骤
---

# 部署手册

1. 先跑全量测试...
2. 打 tag...
3. ...（这里是可能很长的详细内容）
```

`---` 之间的是**元数据**（`name`、`description`），后面是**正文**。启动时把每份文件拆成这两半存进 `self.skills`。

### 2.2 给目录：只暴露名字和描述（`skill_loader.py:48`）

```python
def descriptions(self):
    if not self.skills:
        return "(no skills)"
    return "\n".join(f"  - {n}: {s['meta'].get('description', '-')}" for n, s in self.skills.items())
```

**只返回名字 + 一句描述**，绝不返回正文。这就是"书架目录"。它会被拼进 system prompt（下一节）。

### 2.3 加载全文：用到时才给（`skill_loader.py:54`）

```python
def load(self, name):
    s = self.skills.get(name)
    if not s:
        return f"Error: Unknown skill '{name}'. Available: {', '.join(self.skills.keys())}"
    return f"<skill name=\"{name}\">\n{s['body']}\n</skill>"     # 返回【正文】，包在标签里
```

这才返回**完整正文**，包在 `<skill>` 标签里（方便模型识别边界）。模型调 `load_skill` 工具时走到这里，正文作为工具结果进入对话——现在模型"读到"了详细知识。

---

## 三、目录是怎么进 system prompt 的

Skills 目录不是凭空出现在模型眼前的，是被拼进 system prompt 的。回到第 01 篇提过的 `_render_system_prompt`（`main_agent.py:170`，第 08 篇细讲）：

```python
return self.role.system_prompt_template.format(
    workdir=workdir,
    skills=self.skill_loader.descriptions(),   # ★ 把技能目录填进模板的 {skills} 占位
) + LOOP_GUARD_PROMPT_TAIL
```

于是 system prompt 里会有一段"你可用的技能有：..."。模型每轮都能看到这份目录，知道"需要时可以 load 哪些"。而 `load_skill` 工具（`tool_dispatcher.py:115`）负责真正加载：

```python
"load_skill": lambda **kw: self.skill_loader.load(kw["name"]),
```

**闭环**：`descriptions()` 进 system prompt 让模型知道有什么 → 模型调 `load_skill` → `load()` 把全文喂回。

---

## 四、动手：写一份自己的技能

atlas 当前的 `skills/` 目录是**空的**——所以 `descriptions()` 现在返回 `(no skills)`，system prompt 里那段技能清单是空的。这正好给你一个动手机会。

创建文件 `skills/git-flow/SKILL.md`：

```markdown
---
name: git-flow
description: 本项目的 git 分支与提交规范
---

# Git 工作流规范

- 分支命名：feature/xxx、fix/xxx
- 提交信息必须解释 why，不写 "fix bug"
- 合并前必须跑 pytest
- 永不使用 --no-verify
```

重启 `python main.py`，然后：

1. 输入 `你有哪些可用技能？`——模型会说出 `git-flow` 及其描述（来自 `descriptions()`）。
2. 输入 `按项目规范帮我提交代码`——观察 `atlas.log`，模型会调 `load_skill(name="git-flow")`，然后照着刚加载的规范办事。

你会亲眼看到"平时只知道有这技能 → 用时才加载全文"的两段式过程。

---

## 五、Skills vs 其他"给模型知识"的方式

初学者常把这几个搞混，对比一下：

| 方式 | 什么时候进入上下文 | 适合放什么 |
|------|------------------|-----------|
| **system prompt** | 每轮都在 | 角色人格、铁律、少量高频知识 |
| **Skills** | 模型主动 load 时才进 | 大块、低频、专项的知识手册 |
| **工具（tool）** | 模型调用时执行代码 | 需要"做动作"的能力（读文件、跑命令）|
| **子 Agent** | 派发隔离任务 | 需要独立跑一整段流程的活 |

关键区分：**Skills 给的是"知识"（读了就懂的文字），工具给的是"能力"（执行才有结果的动作）。** 部署手册是 Skill，`bash` 是工具；前者告诉模型"该怎么做"，后者让模型"真的去做"。

> 注：`roles/coding/role.yml` 里有个 `skills_dir: skills/coding`，那是"每个角色有自己技能目录"的预留设计（per-role skills）。MVP 阶段还没实装，当前全局共用 `skills/`。这属于骨架先行、功能后补的典型。

---

## 六、小结

- Skills 解决**上下文预算**问题：平时只让模型看到"技能目录"（名字+描述），用到时才 `load_skill` 加载全文。这叫渐进式披露。
- `SkillLoader` 三件事：启动扫描 `SKILL.md`（YAML 头 + 正文）建目录、`descriptions()` 给目录、`load()` 给全文。
- 目录通过 system prompt 的 `{skills}` 占位让模型知道；`load_skill` 工具负责真正加载。形成"知道有什么 → 用时加载"的闭环。
- **Skills 是"知识"，工具是"能力"**——一个教模型怎么做，一个让模型真去做。

**如果没有 Skills 会怎样？** 你要么把所有专业知识硬塞进 system prompt（贵且稀释注意力），要么模型压根不知道这些知识（乱做）。Skills 是"知识按需取用"的优雅折中，让 Agent 能挂载海量专项知识而不撑爆每次调用。

下一篇：我们已经好几次提到 system prompt 和"角色模板"了。它到底是怎么拼出来的、角色系统怎么工作？这就是 **System Prompt 与角色**。

---

**上一篇 → [06 · 待办与任务](06-待办与任务.md)** ｜ **下一篇 → [08 · System Prompt 与角色](08-SystemPrompt与角色.md)**
