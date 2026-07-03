"""RoleRegistry / RoleProfile 单元测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from core.role_registry import (
    RoleProfile,
    RoleProfileError,
    RoleRegistry,
)


# === Helpers ===

def _write_role(role_dir: Path, content: str) -> Path:
    """在 role_dir 下创建 role.yml,返回路径。"""
    role_dir.mkdir(parents=True, exist_ok=True)
    role_yml = role_dir / "role.yml"
    role_yml.write_text(content, encoding="utf-8")
    return role_yml


MINIMAL_ROLE_YML = """\
name: test_role
display_name: "测试角色"
"""

FULL_ROLE_YML = """\
name: test_role
display_name: "测试角色"
description: "完整字段示例"
version: "0.2.0"
system_prompt_template: |
  You are a test role at {workdir}.
  Skills: {skills}
tools:
  core:
    - bash
    - read_file
  role_pack:
    - custom_tool_a
  enable_subagent: true
  enable_teammates: false
  enable_git: true
  enable_ssh: false
skills_dir: skills/test
hooks_file: .claude/hooks.test.json
workspace: workspaces/test
llm:
  model: claude-opus-4-7
  max_tokens: 8000
  token_budget: 150000
config:
  custom_key: custom_value
"""

TEMPLATES_YML = """\
templates:
  - title: "卡片1"
    icon: "🎴"
    description: "测试卡片"
    prompt: "测试 prompt"
"""


# === Tests ===

class TestRoleProfileLoading:
    """RoleRegistry 加载与字段解析。"""

    def test_load_valid_minimal(self, tmp_path):
        _write_role(tmp_path / "test_role", MINIMAL_ROLE_YML)
        reg = RoleRegistry(roles_dir=tmp_path)
        assert "test_role" in {r.name for r in reg.list_roles()}
        p = reg.get("test_role")
        assert p.name == "test_role"
        assert p.display_name == "测试角色"
        assert p.description == ""
        assert p.version == "0.1.0"  # 默认值
        assert p.core_tools == []
        assert p.role_pack == []
        assert p.enable_subagent is True
        assert p.enable_teammates is False
        assert p.enable_git is False
        assert p.enable_ssh is False
        assert p.templates == []

    def test_load_full_fields(self, tmp_path):
        _write_role(tmp_path / "test_role", FULL_ROLE_YML)
        p = RoleRegistry(roles_dir=tmp_path).get("test_role")
        assert p.description == "完整字段示例"
        assert p.version == "0.2.0"
        assert p.core_tools == ["bash", "read_file"]
        assert p.role_pack == ["custom_tool_a"]
        assert p.enable_subagent is True
        assert p.enable_teammates is False
        assert p.enable_git is True
        assert p.enable_ssh is False
        assert p.skills_dir == Path("skills/test")
        assert p.hooks_file == Path(".claude/hooks.test.json")
        assert p.workspace == Path("workspaces/test")
        assert p.llm == {"model": "claude-opus-4-7", "max_tokens": 8000, "token_budget": 150000}
        assert p.config == {"custom_key": "custom_value"}
        assert "{workdir}" in p.system_prompt_template

    def test_load_with_templates(self, tmp_path):
        role_dir = tmp_path / "test_role"
        _write_role(role_dir, MINIMAL_ROLE_YML)
        (role_dir / "templates.yml").write_text(TEMPLATES_YML, encoding="utf-8")
        p = RoleRegistry(roles_dir=tmp_path).get("test_role")
        assert len(p.templates) == 1
        assert p.templates[0]["title"] == "卡片1"
        assert p.templates[0]["icon"] == "🎴"

    def test_multiple_roles(self, tmp_path):
        _write_role(tmp_path / "role_a", "name: role_a\ndisplay_name: A\n")
        _write_role(tmp_path / "role_b", "name: role_b\ndisplay_name: B\n")
        reg = RoleRegistry(roles_dir=tmp_path)
        names = {r.name for r in reg.list_roles()}
        assert names == {"role_a", "role_b"}

    def test_empty_roles_dir(self, tmp_path):
        """空 roles_dir(目录存在但没子目录)不抛错。"""
        reg = RoleRegistry(roles_dir=tmp_path)
        assert reg.list_roles() == []

    def test_nonexistent_roles_dir(self, tmp_path):
        """roles_dir 完全不存在也不抛错(允许非 atlas 仓库下运行)。"""
        reg = RoleRegistry(roles_dir=tmp_path / "does_not_exist")
        assert reg.list_roles() == []


class TestRoleProfileValidation:
    """字段校验失败应该抛 RoleProfileError(而不是静默 fallback)。"""

    def test_missing_name_raises(self, tmp_path):
        _write_role(tmp_path / "bad", "display_name: 没有 name\n")
        with pytest.raises(RoleProfileError, match="'name' is required"):
            RoleRegistry(roles_dir=tmp_path)

    def test_missing_display_name_raises(self, tmp_path):
        _write_role(tmp_path / "bad", "name: bad\n")
        with pytest.raises(RoleProfileError, match="'display_name' is required"):
            RoleRegistry(roles_dir=tmp_path)

    def test_non_mapping_top_level_raises(self, tmp_path):
        """role.yml 内容不是 mapping(比如是 list)应该抛错。"""
        _write_role(tmp_path / "bad", "- not_a_mapping\n")
        with pytest.raises(RoleProfileError, match="top-level must be a mapping"):
            RoleRegistry(roles_dir=tmp_path)

    def test_invalid_yaml_raises(self, tmp_path):
        """语法错误的 YAML 抛 RoleProfileError(包裹原始异常)。"""
        _write_role(tmp_path / "bad", "name: bad\ndisplay_name: : invalid: yaml")
        with pytest.raises(RoleProfileError, match="failed to load"):
            RoleRegistry(roles_dir=tmp_path)

    def test_duplicate_name_raises(self, tmp_path):
        """两个目录写同一个 name 应该抛错(虽然目录名不同,但 RoleProfile.name 才是 key)。"""
        _write_role(tmp_path / "dir_a", "name: same\ndisplay_name: A\n")
        _write_role(tmp_path / "dir_b", "name: same\ndisplay_name: B\n")
        with pytest.raises(RoleProfileError, match="duplicate role name"):
            RoleRegistry(roles_dir=tmp_path)

    def test_get_unknown_role_raises(self, tmp_path):
        _write_role(tmp_path / "test_role", MINIMAL_ROLE_YML)
        reg = RoleRegistry(roles_dir=tmp_path)
        with pytest.raises(RoleProfileError, match="role 'nonexistent' not found"):
            reg.get("nonexistent")


class TestReload:
    def test_reload_picks_up_new_role(self, tmp_path):
        _write_role(tmp_path / "role_a", "name: role_a\ndisplay_name: A\n")
        reg = RoleRegistry(roles_dir=tmp_path)
        assert {r.name for r in reg.list_roles()} == {"role_a"}

        # 后写一个新 role
        _write_role(tmp_path / "role_b", "name: role_b\ndisplay_name: B\n")
        # 不 reload 时看不到
        assert {r.name for r in reg.list_roles()} == {"role_a"}
        # reload 后能看到
        reg.reload()
        assert {r.name for r in reg.list_roles()} == {"role_a", "role_b"}

    def test_reload_drops_deleted_role(self, tmp_path):
        _write_role(tmp_path / "role_a", "name: role_a\ndisplay_name: A\n")
        _write_role(tmp_path / "role_b", "name: role_b\ndisplay_name: B\n")
        reg = RoleRegistry(roles_dir=tmp_path)
        assert len(reg.list_roles()) == 2

        # 删除 role_b
        import shutil
        shutil.rmtree(tmp_path / "role_b")
        reg.reload()
        assert {r.name for r in reg.list_roles()} == {"role_a"}


class TestRealCodingRole:
    """集成测试:加载 atlas 真实的 coding 角色定义。"""

    def test_real_coding_role_loads(self):
        """直接加载仓库根的 roles/ 目录,验证 coding 角色 spec 合法。"""
        from config.settings import WORKDIR

        roles_dir = WORKDIR / "roles"
        if not roles_dir.exists():
            pytest.skip(f"roles_dir not present: {roles_dir}")

        reg = RoleRegistry(roles_dir=roles_dir)
        names = {r.name for r in reg.list_roles()}
        assert "coding" in names, f"coding role not found, available: {names}"

        p = reg.get("coding")
        assert p.display_name  # 非空
        assert p.system_prompt_template  # 应该有 prompt 模板
        # coding 角色的工具能力开关
        assert p.enable_subagent is True
        assert p.enable_teammates is True
        assert p.enable_git is True
        assert p.enable_ssh is True
        # 模板卡应该有内容(我们写了 6 张)
        assert len(p.templates) >= 1


class TestGlobalRegistry:
    """get_registry() 单例语义。"""

    def test_singleton_same_instance(self):
        from core import role_registry

        # 清掉可能的缓存(因为其他测试可能初始化过)
        role_registry._registry = None

        a = role_registry.get_registry()
        b = role_registry.get_registry()
        assert a is b


class TestToolDispatcherFiltering:
    """ToolDispatcher 接受 RoleProfile 后的工具白名单过滤。"""

    @pytest.fixture
    def mock_managers(self):
        """所有 manager 用 MagicMock 替代;过滤逻辑不依赖真实 manager。"""
        from unittest.mock import MagicMock
        return {
            "todo_mgr": MagicMock(),
            "skill_loader": MagicMock(),
            "task_mgr": MagicMock(),
            "bg_mgr": MagicMock(),
            "team_mgr": MagicMock(),
            "bus": MagicMock(),
        }

    def test_no_role_returns_all_49_tools(self, mock_managers):
        """role=None 时退化为"全开"——49 个工具(base 5 + task 5 + team 2 + 通信 3 +
        control 3 + todo 1 + subagent 1 + skill 1 + background 2 + ssh 9 + git 17)。"""
        from tools.tool_dispatcher import ToolDispatcher
        d = ToolDispatcher(**mock_managers, role=None)
        tools = d.get_tools()
        assert len(tools) == 49, f"expected 49 tools, got {len(tools)}"

    def test_role_with_only_tier1_open(self, mock_managers):
        """所有 enable_* = False, core 留空 → 只剩 Tier 1 工具。"""
        from tools.tool_dispatcher import ToolDispatcher, TIER1_TOOL_NAMES
        role = RoleProfile(
            name="minimal", display_name="m",
            enable_subagent=False, enable_teammates=False,
            enable_git=False, enable_ssh=False,
        )
        d = ToolDispatcher(**mock_managers, role=role)
        names = {t["name"] for t in d.get_tools()}
        assert names == set(TIER1_TOOL_NAMES), f"diff: {names ^ set(TIER1_TOOL_NAMES)}"

    def test_role_enable_git_only(self, mock_managers):
        """只开 enable_git → Tier 1 + 17 个 git_* 工具,无 ssh / teammate / subagent。"""
        from tools.tool_dispatcher import ToolDispatcher, TIER1_TOOL_NAMES
        role = RoleProfile(
            name="git_role", display_name="g",
            enable_git=True,
            enable_subagent=False, enable_teammates=False, enable_ssh=False,
        )
        d = ToolDispatcher(**mock_managers, role=role)
        names = {t["name"] for t in d.get_tools()}

        git_tools = {n for n in names if n.startswith("git_")}
        assert len(git_tools) == 17
        assert names >= set(TIER1_TOOL_NAMES)
        assert "ssh_exec" not in names
        assert "background_ssh_exec" not in names
        assert "spawn_teammate" not in names
        assert "task" not in names

    def test_role_enable_ssh_only(self, mock_managers):
        """只开 enable_ssh → Tier 1 + 9 个 ssh_* 工具(含 background_ssh_exec)。"""
        from tools.tool_dispatcher import ToolDispatcher
        role = RoleProfile(
            name="ssh_role", display_name="s",
            enable_ssh=True,
            enable_subagent=False, enable_teammates=False, enable_git=False,
        )
        d = ToolDispatcher(**mock_managers, role=role)
        names = {t["name"] for t in d.get_tools()}
        ssh_names = {n for n in names if n.startswith("ssh_") or n == "background_ssh_exec"}
        assert len(ssh_names) == 9, f"expected 9 ssh tools, got {ssh_names}"
        assert "git_status" not in names

    def test_role_pack_explicit_tool(self, mock_managers):
        """role_pack 里显式列出的工具应被允许,即便 enable_xxx 为 false。"""
        from tools.tool_dispatcher import ToolDispatcher
        role = RoleProfile(
            name="pack_role", display_name="p",
            role_pack=["git_log"],  # 单独放一个 git 工具
            enable_git=False,        # 类别开关关
        )
        d = ToolDispatcher(**mock_managers, role=role)
        names = {t["name"] for t in d.get_tools()}
        assert "git_log" in names, "role_pack 工具应被允许"
        assert "git_status" not in names, "其他 git_* 应被禁"

    def test_core_tools_explicit_list(self, mock_managers):
        """core_tools 显式列出 → 只允许列表里的工具(不走 Tier1 默认)。"""
        from tools.tool_dispatcher import ToolDispatcher
        role = RoleProfile(
            name="strict", display_name="s",
            core_tools=["bash", "read_file"],  # 显式只允许这俩
            enable_subagent=False, enable_teammates=False,
            enable_git=False, enable_ssh=False,
        )
        d = ToolDispatcher(**mock_managers, role=role)
        names = {t["name"] for t in d.get_tools()}
        assert names == {"bash", "read_file"}, f"got: {names}"

    def test_get_handler_also_filters(self, mock_managers):
        """get_handler 和 get_tools 一致过滤:禁用的工具返回 None,允许的返回 callable。"""
        from tools.tool_dispatcher import ToolDispatcher
        role = RoleProfile(
            name="r", display_name="r",
            enable_git=False, enable_ssh=False, enable_teammates=False,
        )
        d = ToolDispatcher(**mock_managers, role=role)
        assert d.get_handler("git_status") is None
        assert d.get_handler("ssh_exec") is None
        assert d.get_handler("spawn_teammate") is None
        assert callable(d.get_handler("bash"))
        assert callable(d.get_handler("read_file"))

    def test_unknown_tool_returns_none(self, mock_managers):
        """不存在的工具名总是返回 None(无论 role 配置如何)。"""
        from tools.tool_dispatcher import ToolDispatcher
        d = ToolDispatcher(**mock_managers, role=None)
        assert d.get_handler("nonexistent_tool") is None

    def test_coding_role_full_49(self, mock_managers):
        """atlas 的 coding 角色配置(全开)等同于 49 工具全开。"""
        from tools.tool_dispatcher import ToolDispatcher
        role = RoleProfile(
            name="coding", display_name="c",
            enable_subagent=True, enable_teammates=True,
            enable_git=True, enable_ssh=True,
        )
        d = ToolDispatcher(**mock_managers, role=role)
        assert len(d.get_tools()) == 49
