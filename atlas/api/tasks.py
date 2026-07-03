"""任务 HTTP API — 走共享 runtime.task_mgr,对 TaskManager 的薄封装。

路由:
- ``GET /tasks``                  列出全部
- ``POST /tasks``                 新建 {subject, description?}
- ``PATCH /tasks/{id}``           更新 {status?, owner?, addBlockedBy?, removeBlockedBy?}
- ``DELETE /tasks/{id}``          软删(等价于 PATCH status=deleted)

为什么 PATCH 用 partial-update:对应前端 Sidebar 的"完成/认领"按钮,
每次只动一个字段,不需要 PUT 全量。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from atlas.api.runtime import get_runtime


logger = logging.getLogger("atlas.api.tasks")

router = APIRouter()


class TaskCreateBody(BaseModel):
    subject: str
    description: str = ""


class TaskPatchBody(BaseModel):
    status: str | None = None  # pending / in_progress / completed / deleted
    owner: str | None = None
    addBlockedBy: list[int] | None = None
    removeBlockedBy: list[int] | None = None


@router.get("/tasks")
async def list_tasks() -> dict[str, Any]:
    mgr = get_runtime().task_mgr
    items = mgr.list_dicts()
    # 按状态分组,前端按角色/状态展示更方便(MVP 只一个 coding 角色,所以这里不分角色)
    return {"tasks": items}


@router.post("/tasks")
async def create_task(body: TaskCreateBody) -> dict[str, Any]:
    if not body.subject.strip():
        raise HTTPException(400, "subject 不能为空")
    mgr = get_runtime().task_mgr
    # TaskManager.create 返回 JSON 字符串(对 LLM 友好),HTTP 这边再 parse 回 dict
    return json.loads(mgr.create(body.subject, body.description))


@router.patch("/tasks/{tid}")
async def patch_task(tid: int, body: TaskPatchBody) -> dict[str, Any]:
    mgr = get_runtime().task_mgr

    # owner 单独走 claim 路径(它会顺带把 status 改成 in_progress)
    if body.owner is not None:
        result = mgr.claim(tid, body.owner)
        if result.startswith("Error"):
            raise HTTPException(404, result)

    # status/blockedBy 走 update
    if (
        body.status is not None
        or body.addBlockedBy is not None
        or body.removeBlockedBy is not None
    ):
        try:
            result = mgr.update(
                tid,
                status=body.status,
                add_blocked_by=body.addBlockedBy,
                remove_blocked_by=body.removeBlockedBy,
            )
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        # status=deleted 时 update 返回 "Task X deleted",不是 JSON
        if isinstance(result, str) and result.startswith("Task ") and "deleted" in result:
            return {"id": tid, "deleted": True}
        return json.loads(result)

    # 只 PATCH 了 owner 的情况:返回最新状态
    try:
        return json.loads(mgr.get(tid))
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@router.delete("/tasks/{tid}")
async def delete_task(tid: int) -> dict[str, Any]:
    mgr = get_runtime().task_mgr
    try:
        mgr.update(tid, status="deleted")
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    return {"id": tid, "deleted": True}
