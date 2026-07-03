"""桌面壳后端的全局运行时:进程内单例的管理器集合 + 角色定义。

为什么集中在这里:
    MainAgent 构造要 6 个管理器 + role + hook_manager,每个 ChatSession 都自己 new 一遍
    会让 TodoManager/TaskManager 的磁盘文件锁、TeammateManager 的后台线程被多次启动。
    桌面壳进程里这些管理器是共享的(disk state 单一),agent 只持有引用,所以挪到全局。

不要把这个文件想成 IoC 容器——只是为了把 main.py 里的初始化逻辑抽出来同时让 FastAPI 用。
REPL 入口仍各自构造一份(进程隔离,不冲突)。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Optional, TYPE_CHECKING

from config.settings import WORKDIR
from core.role_registry import get_registry, RoleProfileError
from managers.background_manager import BackgroundManager
from managers.hook_manager import HookManager, HookContext, set_current_hook_manager
from managers.message_bus import MessageBus
from managers.skill_loader import SkillLoader
from managers.task_manager import TaskManager
from managers.teammate_manager import TeammateManager
from managers.todo_manager import TodoManager

if TYPE_CHECKING:
    from core.role_registry import RoleProfile


logger = logging.getLogger("atlas.api.runtime")


@dataclass
class AtlasRuntime:
    """共享的管理器集合 + 默认角色。"""
    todo_mgr: TodoManager
    task_mgr: TaskManager
    bg_mgr: BackgroundManager
    bus: MessageBus
    skill_loader: SkillLoader
    team_mgr: TeammateManager
    hook_mgr: HookManager
    default_role: "Optional[RoleProfile]"


_runtime: Optional[AtlasRuntime] = None
_runtime_lock = threading.Lock()


def get_runtime() -> AtlasRuntime:
    """懒构造全局 runtime,首次访问时初始化。

    线程安全:用进程级锁挡住并发首次 init。
    """
    global _runtime
    if _runtime is not None:
        return _runtime
    with _runtime_lock:
        if _runtime is not None:
            return _runtime
        _runtime = _build_runtime()
        return _runtime


def _build_runtime() -> AtlasRuntime:
    todo_mgr = TodoManager()
    task_mgr = TaskManager()
    bg_mgr = BackgroundManager()
    bus = MessageBus()
    skill_loader = SkillLoader()
    team_mgr = TeammateManager(bus, task_mgr)

    hook_mgr = HookManager()
    set_current_hook_manager(hook_mgr)  # 让 llm_client/compression 等跨模块也能 fire
    team_mgr.set_hook_manager(hook_mgr)
    if hook_mgr.is_active():
        hook_mgr.run_hooks(
            "SessionStart",
            HookContext(agent_role="lead", cwd=str(WORKDIR)),
        )

    try:
        role = get_registry().get("coding")
        logger.info("loaded role: %s (%s) — workspace=%s", role.name, role.display_name, WORKDIR)
    except RoleProfileError as e:
        logger.warning("role 'coding' not loaded — fallback to no-role mode. (%s)", e)
        role = None

    return AtlasRuntime(
        todo_mgr=todo_mgr,
        task_mgr=task_mgr,
        bg_mgr=bg_mgr,
        bus=bus,
        skill_loader=skill_loader,
        team_mgr=team_mgr,
        hook_mgr=hook_mgr,
        default_role=role,
    )
