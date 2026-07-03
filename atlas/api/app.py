"""FastAPI 应用工厂 + 路由集合。

MVP 范围(Round 1):
- ``GET /health`` 健康检查
- ``GET /roles`` 列出可用角色
- ``POST /chat`` 提交一次对话(Round 1 仅 echo,Round 2 接 MainAgent)
- ``GET /events?session=X`` SSE 流(Round 1 推 echo 事件)
- 静态前端:挂载 ``frontend/dist/`` 到根路径 ``/``

CORS:全程 127.0.0.1,不需要跨域;但 PyWebView 注入的页面 origin 是 ``http://127.0.0.1:<port>``,
本应用就是这个 host,所以不开 CORS。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.role_registry import get_registry, RoleProfileError
from atlas.api.session import get_session_registry, ChatSession
from atlas.api.runtime import get_runtime
from atlas.api.tasks import router as tasks_router
from atlas.api.templates import router as templates_router


logger = logging.getLogger("atlas.api")


# === 前端静态资源路径解析 ===

def _frontend_dist() -> Path | None:
    """定位 frontend/dist 目录;不存在返回 None(开发期允许后端先跑)。"""
    # frozen 模式:PyInstaller 把 frontend/dist 打包到 _MEIPASS
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "frontend" / "dist"
        if candidate.exists():
            return candidate
    # 开发模式:从仓库根找
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / "frontend" / "dist"
    return candidate if candidate.exists() else None


# === Pydantic 模型 ===

class ChatRequest(BaseModel):
    text: str
    role: str | None = None  # 默认用 session.role_name
    images: list[str] | None = None  # 图片路径列表(Round 2 接)


class ChatSessionCreate(BaseModel):
    role: str = "coding"


class SessionLLMPatch(BaseModel):
    """PATCH /chat/session/{sid}/llm 的 body。

    各字段语义:
    - ``model=None`` 等于清掉 model 一项的覆盖(回到全局默认)
    - ``workspace=None`` 等于清掉 workspace 一项的覆盖
    - ``clear=True`` 一次清空全部 llm 相关覆盖(model + workspace)
    """
    model: str | None = None
    workspace: str | None = None
    clear: bool = False  # 显式清空所有 llm 相关覆盖


# === 应用工厂 ===

def create_app() -> FastAPI:
    app = FastAPI(title="atlas desktop", version="0.1.0")
    registry = get_session_registry()

    # 外置路由(任务管理 / 模板 — 见 atlas/api/tasks.py / templates.py)
    app.include_router(tasks_router)
    app.include_router(templates_router)

    @app.on_event("startup")
    async def _warmup_runtime() -> None:
        """启动时预构造管理器/Hook/角色,避免首次 /chat 时拖 5s+ 阻塞 SSE。"""
        await asyncio.to_thread(get_runtime)

    # ---------- 系统级 ----------

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "version": app.version}

    @app.get("/roles")
    async def list_roles() -> dict[str, Any]:
        try:
            roles = get_registry().list_roles()
        except RoleProfileError as e:
            raise HTTPException(500, detail=str(e)) from e
        return {
            "roles": [
                {
                    "name": r.name,
                    "display_name": r.display_name,
                    "description": r.description,
                    "version": r.version,
                }
                for r in roles
            ]
        }

    # ---------- 会话管理 ----------

    @app.post("/chat/session")
    async def create_session(payload: ChatSessionCreate) -> dict[str, Any]:
        """新建一个会话(对应"新建任务"按钮)。"""
        try:
            get_registry().get(payload.role)
        except RoleProfileError as e:
            raise HTTPException(400, detail=str(e)) from e
        sess = registry.create(role_name=payload.role)
        return {"session_id": sess.id, "role": sess.role_name}

    @app.get("/chat/sessions")
    async def list_sessions() -> dict[str, Any]:
        sessions = registry.list()
        return {
            "sessions": [
                {
                    "id": s.id,
                    "role": s.role_name,
                    "messages": len(s.history),
                }
                for s in sessions
            ]
        }

    @app.patch("/chat/session/{sid}/llm")
    async def patch_session_llm(sid: str, body: SessionLLMPatch) -> dict[str, Any]:
        """per-会话 LLM 覆盖(方案 §8.6.5)。

        sess.overrides 是 dict 引用,MainAgent 持有同一引用,改完下一次 _call_llm 即生效。
        语义:
        - ``clear=true``:清全部覆盖(model + workspace)
        - 否则按"用户实际传了哪些字段"独立更新:传 null = 清单项,传字符串 = 设值
        - workspace 会做"路径存在 + 是目录"校验,通过后写绝对路径
        """
        sess = registry.get(sid)
        if sess is None:
            raise HTTPException(404, f"session not found: {sid}")

        if body.clear:
            sess.overrides.pop("model", None)
            sess.overrides.pop("workspace", None)
            return {"session_id": sid, "overrides": dict(sess.overrides)}

        # Pydantic V1/V2 都暴露 model_fields_set;V1 还有 __fields_set__ 兼容
        fields_set = getattr(body, "model_fields_set", None) or getattr(body, "__fields_set__", set())

        if "model" in fields_set:
            if body.model is None:
                sess.overrides.pop("model", None)
            else:
                sess.overrides["model"] = body.model

        if "workspace" in fields_set:
            if body.workspace is None:
                sess.overrides.pop("workspace", None)
            else:
                path = Path(body.workspace).expanduser()
                if not path.is_dir():
                    raise HTTPException(400, f"workspace 不存在或不是目录: {path}")
                sess.overrides["workspace"] = str(path.resolve())

        return {"session_id": sid, "overrides": dict(sess.overrides)}

    # ---------- 对话主入口 ----------

    @app.post("/chat")
    async def chat(payload: ChatRequest, request: Request) -> dict[str, Any]:
        """提交一次对话:同步阻塞跑 MainAgent.agent_loop,工具/流式事件经 SSE 推前端。

        从 query string 取 session 参数(``?session=<id>``),为了让前端发 JSON body 时
        不需要再塞一遍 session_id。
        """
        sid = request.query_params.get("session")
        if not sid:
            raise HTTPException(400, "missing ?session=<id>")
        sess = registry.get(sid)
        if sess is None:
            raise HTTPException(404, f"session not found: {sid}")

        # 同会话并发提交直接拒(防止两次提交把 agent.event_emitter 互相覆盖)
        if not sess.busy.acquire(blocking=False):
            raise HTTPException(409, "session is busy")

        try:
            runtime = get_runtime()
            # ensure_agent 失败的常见原因是 token 缺失(ValueError)/ 角色加载失败,
            # 直接 raise 会冒泡成 FastAPI 默认 500(generic "Internal Server Error",不带 detail),
            # 前端只能看到 [发送失败] /chat 500 而看不到根因。所以包一层 try,
            # 通过 SSE 发 agent_error 把具体提示推给前端,HTTP 也返 200 让 fetch 不抛错。
            try:
                agent = sess.ensure_agent(runtime)
            except ValueError as e:
                hint = str(e)
                if "ANTHROPIC_AUTH_TOKEN" in hint:
                    if getattr(sys, "frozen", False):
                        hint += f"\n请编辑 {Path(sys.executable).parent / '.env'} 填入 token 后重启 atlas。"
                    else:
                        hint += "\n请在仓库根的 .env 中填入 ANTHROPIC_AUTH_TOKEN。"
                logger.warning("[chat] ensure_agent failed for session %s: %s", sid, e)
                await sess.event_queue.put({
                    "event": "agent_error",
                    "data": {"error": hint},
                })
                return {"ok": False, "session_id": sid, "error": hint}
            except Exception as e:
                logger.exception("[chat] ensure_agent crashed for session %s", sid)
                await sess.event_queue.put({
                    "event": "agent_error",
                    "data": {"error": f"{type(e).__name__}: {e}"},
                })
                return {"ok": False, "session_id": sid, "error": str(e)}

            # cross-thread emitter:agent_loop 跑在 worker 线程,event_queue 属于 asyncio loop,
            # 必须通过 call_soon_threadsafe 才能安全投递。loop 已关时(关窗口/退出)静默吞掉。
            loop = asyncio.get_running_loop()

            def emit(event: str, data: dict[str, Any]) -> None:
                msg = {"event": event, "data": data}
                try:
                    loop.call_soon_threadsafe(sess.event_queue.put_nowait, msg)
                except RuntimeError:
                    pass

            agent.event_emitter = emit

            # 把 user 输入入 history(content block 形式,跟 main.py REPL 保持一致)
            user_content = [{"type": "text", "text": payload.text}]
            sess.history.append({"role": "user", "content": user_content})

            # 先发 user_message 给前端(虽然前端已经乐观更新,但 SSE 流也回放一遍便于审计)
            await sess.event_queue.put({
                "event": "user_message",
                "data": {"text": payload.text},
            })

            # 真正跑 agent;线程池里跑避免堵 ASGI 事件循环
            try:
                await asyncio.to_thread(agent.agent_loop, sess.history)
            except Exception as e:
                logger.exception("agent_loop crashed for session %s", sid)
                # agent_loop 的 finally 已经发过 agent_done,这里只补 agent_error 详情。
                # 不 raise HTTPException — FastAPI 默认 500 在前端被 fetch 抛成
                # `[发送失败] /chat 500: Internal Server Error`,会盖住 agent_error 提示。
                # 改为 200 返错误体,让前端只通过 agent_error 通道展示根因。
                await sess.event_queue.put({
                    "event": "agent_error",
                    "data": {"error": f"{type(e).__name__}: {e}"},
                })
                return {"ok": False, "session_id": sid, "error": str(e)}
            finally:
                agent.event_emitter = None
        finally:
            sess.busy.release()

        return {"ok": True, "session_id": sid}

    # ---------- SSE 事件流 ----------

    @app.get("/events")
    async def events(session: str) -> StreamingResponse:
        """单向 SSE 流:把 session.event_queue 中的事件推给前端。

        前端 EventSource 连上后保持长连接,每条事件是 ``event: <name>\\ndata: <json>\\n\\n``。
        客户端断开时,Starlette 会在下一次 yield 时检测到 ClientDisconnect。
        """
        sess = registry.get(session)
        if sess is None:
            raise HTTPException(404, f"session not found: {session}")

        async def gen():
            # 连上时先发一个 hello,让前端知道流活着
            yield f"event: hello\ndata: {json.dumps({'session': session})}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(sess.event_queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    # 心跳,防中间代理掐连接
                    yield ": ping\n\n"
                    continue
                event = msg.get("event", "message")
                data = json.dumps(msg.get("data", {}), ensure_ascii=False)
                yield f"event: {event}\ndata: {data}\n\n"

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # ---------- 静态前端 ----------

    dist = _frontend_dist()
    if dist is not None:
        # 把构建好的 frontend/dist 挂到根:打开 http://host:port/ 即看到前端
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        async def root_index() -> FileResponse:
            return FileResponse(dist / "index.html")

        @app.get("/{path:path}")
        async def spa_fallback(path: str) -> FileResponse:
            """SPA fallback:任何未命中后端路由的路径都返回 index.html(让前端 router 接管)。

            因为这条注册在最后,FastAPI 的路由顺序保证 /chat /events 等 API 路由优先匹配。
            """
            target = dist / path
            if target.is_file():
                return FileResponse(target)
            return FileResponse(dist / "index.html")
    else:
        logger.warning(
            "[atlas.api] frontend/dist not found — UI 不可用,只能用 API。请先在 frontend/ 跑 `npm install && npm run build`。"
        )

        @app.get("/")
        async def no_frontend_hint() -> dict[str, str]:
            return {
                "warning": "frontend/dist 不存在",
                "hint": "cd frontend && npm install && npm run build",
            }

    return app
