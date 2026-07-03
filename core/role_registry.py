"""角色注册表 — atlas 对比 gena 的核心扩展。

读 ``roles/<name>/role.yml`` 与可选的 ``templates.yml``，构造 RoleProfile，
注入 ToolDispatcher / MainAgent 实现 per-role 工具白名单与 system_prompt 模板化。

MVP 阶段:
- ``workspace`` / ``hooks_file`` / ``skills_dir`` 字段仅作占位，Phase B 才真正生效;
- subagent 暂不接 RoleProfile（独立工具表）。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

from config.settings import WORKDIR


def _resource_root() -> Path:
    """返回打包资源根目录。

    PyInstaller onedir 模式下设置 ``sys._MEIPASS`` 为 ``<exe_dir>/_internal``;
    非 frozen 模式下回退到 WORKDIR(开发态等价于仓库根)。
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return WORKDIR


class RoleProfileError(ValueError):
    """RoleProfile 加载 / 校验失败。"""


@dataclass
class RoleProfile:
    """单个角色的完整定义，对应 roles/<name>/role.yml 文件。

    详细 schema 见 docs/桌面多角色 Agent 平台方案.md §5.1。
    """

    name: str
    display_name: str
    description: str = ""
    version: str = "0.1.0"
    system_prompt_template: str = ""

    # === 工具白名单 ===
    core_tools: list[str] = field(default_factory=list)  # 留空 = Tier 1 全开
    role_pack: list[str] = field(default_factory=list)
    enable_subagent: bool = True
    enable_teammates: bool = False
    enable_git: bool = False
    enable_ssh: bool = False

    # === 路径（MVP 阶段后三项均占位，Phase B 才真正生效） ===
    skills_dir: Path = Path("skills")
    hooks_file: Optional[Path] = None
    workspace: Path = Path(".")

    # === LLM 覆盖 ===
    llm: dict = field(default_factory=dict)

    # === 角色级自定义键值（工具自己读取） ===
    config: dict = field(default_factory=dict)

    # === 模板卡（从 templates.yml 加载,空状态展示用） ===
    templates: list[dict] = field(default_factory=list)


class RoleRegistry:
    """扫描 ``roles/`` 目录,加载所有 role.yml 到内存。

    一个 RoleRegistry 对应一个 atlas 实例;通过 ``get_registry()`` 拿全局单例。
    """

    def __init__(self, roles_dir: Optional[Path] = None):
        if roles_dir is not None:
            self._roles_dir = Path(roles_dir)
        else:
            # 优先用 WORKDIR/roles(开发模式 / 用户自定义角色目录),
            # 否则回退到打包资源里的 roles(frozen 模式下 _internal/roles)。
            workdir_roles = WORKDIR / "roles"
            if workdir_roles.exists():
                self._roles_dir = workdir_roles
            else:
                self._roles_dir = _resource_root() / "roles"
        self._profiles: dict[str, RoleProfile] = {}
        self._load_all()

    def _load_all(self) -> None:
        """扫描 roles_dir,加载每个子目录下的 role.yml。

        roles_dir 不存在时静默跳过(允许在非 atlas 仓库 / 测试环境下运行)。
        """
        if not self._roles_dir.exists():
            return
        for role_dir in sorted(self._roles_dir.iterdir()):
            if not role_dir.is_dir():
                continue
            role_yml = role_dir / "role.yml"
            if not role_yml.exists():
                continue
            try:
                profile = self._load_one(role_dir)
            except RoleProfileError:
                raise
            except Exception as e:
                raise RoleProfileError(f"failed to load {role_yml}: {e}") from e
            if profile.name in self._profiles:
                raise RoleProfileError(
                    f"duplicate role name '{profile.name}' "
                    f"(from {role_dir} and existing entry)"
                )
            self._profiles[profile.name] = profile

    def _load_one(self, role_dir: Path) -> RoleProfile:
        """加载单个角色目录下的 role.yml + templates.yml。"""
        role_yml = role_dir / "role.yml"
        raw = yaml.safe_load(role_yml.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise RoleProfileError(f"{role_yml}: top-level must be a mapping, got {type(raw).__name__}")

        if not raw.get("name"):
            raise RoleProfileError(f"{role_yml}: 'name' is required")
        if not raw.get("display_name"):
            raise RoleProfileError(f"{role_yml}: 'display_name' is required")

        tools = raw.get("tools") or {}
        if not isinstance(tools, dict):
            raise RoleProfileError(f"{role_yml}: 'tools' must be a mapping, got {type(tools).__name__}")

        # 模板卡(可选)
        templates: list[dict] = []
        templates_yml = role_dir / "templates.yml"
        if templates_yml.exists():
            t_raw = yaml.safe_load(templates_yml.read_text(encoding="utf-8")) or {}
            templates = t_raw.get("templates") or []
            if not isinstance(templates, list):
                raise RoleProfileError(f"{templates_yml}: 'templates' must be a list")

        return RoleProfile(
            name=raw["name"],
            display_name=raw["display_name"],
            description=raw.get("description", ""),
            version=raw.get("version", "0.1.0"),
            system_prompt_template=raw.get("system_prompt_template", ""),
            core_tools=tools.get("core") or [],
            role_pack=tools.get("role_pack") or [],
            enable_subagent=bool(tools.get("enable_subagent", True)),
            enable_teammates=bool(tools.get("enable_teammates", False)),
            enable_git=bool(tools.get("enable_git", False)),
            enable_ssh=bool(tools.get("enable_ssh", False)),
            skills_dir=Path(raw.get("skills_dir", "skills")),
            hooks_file=Path(raw["hooks_file"]) if raw.get("hooks_file") else None,
            workspace=Path(raw.get("workspace", ".")),
            llm=raw.get("llm") or {},
            config=raw.get("config") or {},
            templates=templates,
        )

    def list_roles(self) -> list[RoleProfile]:
        """返回所有已加载角色的列表(按 name 排序)。"""
        return [self._profiles[n] for n in sorted(self._profiles)]

    def get(self, name: str) -> RoleProfile:
        """按名字取角色;不存在抛 RoleProfileError。"""
        if name not in self._profiles:
            available = sorted(self._profiles)
            raise RoleProfileError(
                f"role '{name}' not found; available: {available or '(none)'}"
            )
        return self._profiles[name]

    def reload(self) -> None:
        """清空缓存并重新扫描。用于配置热更新。"""
        self._profiles.clear()
        self._load_all()


# === 全局单例 ===

_registry: Optional[RoleRegistry] = None


def get_registry() -> RoleRegistry:
    """惰性初始化的全局 RoleRegistry。

    首次调用时扫描 ``WORKDIR/roles/``;后续调用复用同一实例。
    测试中如需重置,直接 ``import core.role_registry; role_registry._registry = None``。
    """
    global _registry
    if _registry is None:
        _registry = RoleRegistry()
    return _registry
