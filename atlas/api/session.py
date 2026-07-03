"""会话状态:每个浏览器 tab / 任务对应一个 ChatSession,持有自己的 history + agent。

MVP 阶段:
- 全部驻留进程内 dict(session_id -> ChatSession);进程退出即丢
- 后续 Phase B 把会话 history 持久化到 SQLite (DB_PATH)

注意会话不是任务——一个任务(persistent task)可以有多次会话延续,这部分由前端管。
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional, TYPE_CHECKING

from core.role_registry import get_registry, RoleProfileError

if TYPE_CHECKING:
    from agents.main_agent import MainAgent
    from atlas.api.runtime import AtlasRuntime


@dataclass
class ChatSession:
    """单次对话的状态容器。

    后端把它注入 MainAgent;同时给 /events SSE 一个事件队列做单向通道。
    """

    id: str
    role_name: str = "coding"
    history: list[dict] = field(default_factory=list)
    # 覆盖 RoleProfile 默认的 per-任务参数(§8.6.5)
    overrides: dict[str, Any] = field(default_factory=dict)
    # SSE 推送队列(后端 → 前端):每条消息是 {"event": "...", "data": {...}}
    event_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    # 跑 Agent 时持有锁,避免同一会话并发提交两条 /chat
    busy: threading.Lock = field(default_factory=threading.Lock)
    # 懒构造的 MainAgent 实例;首次 POST /chat 时由 ensure_agent 填充
    agent: "Optional[MainAgent]" = None

    def ensure_agent(self, runtime: "AtlasRuntime") -> "MainAgent":
        """确保 self.agent 存在,首次调用时构造。

        每个会话独立一个 MainAgent —— history 由 ChatSession 持有,但管理器(team/task/bg/...)
        在所有会话间共享。Agent 内部还有 loop_detector / progress_tracker 这些"单次请求内"
        的状态,虽然每轮 agent_loop 会重置,但放每会话一份避免任何潜在串扰。
        """
        if self.agent is not None:
            return self.agent
        # 解析角色(允许会话使用与默认不同的角色,Round 3 切换会用到)
        role = runtime.default_role
        if self.role_name and (role is None or self.role_name != role.name):
            try:
                role = get_registry().get(self.role_name)
            except RoleProfileError:
                role = runtime.default_role  # 找不到就退回默认

        from agents.main_agent import MainAgent  # 局部 import 避开循环依赖
        self.agent = MainAgent(
            todo_mgr=runtime.todo_mgr,
            bg_mgr=runtime.bg_mgr,
            bus=runtime.bus,
            task_mgr=runtime.task_mgr,
            skill_loader=runtime.skill_loader,
            team_mgr=runtime.team_mgr,
            hook_manager=runtime.hook_mgr,
            role=role,
            event_emitter=None,  # 由 POST /chat 在调用前临时绑定
            # 共享同一个 dict 引用:后续 PATCH /chat/session/<id>/llm 直接 mutate
            # self.overrides 就能让下一次 _call_llm 看到,无需重建 Agent。
            session_overrides=self.overrides,
        )
        return self.agent


class SessionRegistry:
    """全局 session 注册表(进程内单例)。"""

    def __init__(self) -> None:
        self._sessions: dict[str, ChatSession] = {}
        self._lock = threading.Lock()

    def create(self, role_name: str = "coding") -> ChatSession:
        sid = uuid.uuid4().hex[:12]
        sess = ChatSession(id=sid, role_name=role_name)
        with self._lock:
            self._sessions[sid] = sess
        return sess

    def get(self, sid: str) -> ChatSession | None:
        with self._lock:
            return self._sessions.get(sid)

    def list(self) -> list[ChatSession]:
        with self._lock:
            return list(self._sessions.values())


_registry: SessionRegistry | None = None


def get_session_registry() -> SessionRegistry:
    global _registry
    if _registry is None:
        _registry = SessionRegistry()
    return _registry
