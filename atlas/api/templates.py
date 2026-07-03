"""GET /roles/{name}/templates — 加载 roles/<name>/templates.yml。

前端 Welcome.svelte 进入空状态时拉一次,失败回退本地默认。

为什么单独一个文件:keep app.py 短;templates 加载逻辑(frozen 资源回退)以后还会扩展。
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException

from config.settings import WORKDIR


logger = logging.getLogger("atlas.api.templates")

router = APIRouter()


def _templates_path(role_name: str) -> Path | None:
    """定位 roles/<name>/templates.yml。

    与 RoleRegistry 的资源回退保持一致:cwd/roles 优先,frozen 时 _MEIPASS 兜底。
    """
    candidates = [WORKDIR / "roles" / role_name / "templates.yml"]
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "roles" / role_name / "templates.yml")
    for p in candidates:
        if p.is_file():
            return p
    return None


@router.get("/roles/{name}/templates")
async def get_role_templates(name: str) -> dict[str, Any]:
    path = _templates_path(name)
    if path is None:
        # 没配模板等价于返回空列表,前端会自己用兜底卡
        return {"role": name, "templates": []}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        logger.warning("[templates] 加载 %s 失败: %s", path, e)
        raise HTTPException(500, f"templates.yml 解析失败: {e}") from e
    items = data.get("templates") or []
    # 规范化字段,前端只取这 4 个
    normalized = [
        {
            "title": t.get("title", ""),
            "icon": t.get("icon", "✨"),
            "description": t.get("description", ""),
            "prompt": t.get("prompt", ""),
        }
        for t in items
        if isinstance(t, dict)
    ]
    return {"role": name, "templates": normalized}
