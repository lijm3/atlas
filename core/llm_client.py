"""
LLM 客户端 - 统一的 LLM API 调用
"""
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter

from config.settings import LLMConfig
from utils.llm_logger import llm_logger

# 多数 LLM 网关返回 UTF-8，但未带 charset；requests 默认按 ISO-8859-1 解码会导致中文乱码。
_DEFAULT_TEXT_ENCODING = "utf-8"


def _is_frozen_windows() -> bool:
    return sys.platform == "win32" and getattr(sys, "frozen", False)


class _MemoryCAAdapter(HTTPAdapter):
    """Use an SSLContext with CA data loaded from memory.

    In PyInstaller builds on Windows, OpenSSL can terminate the process with
    OPENSSL_Applink when requests/urllib3 asks OpenSSL to read certifi's CA
    bundle from a file. Loading the bundle as cadata avoids that file path.
    """

    def __init__(self, ssl_context: Any, *args, **kwargs) -> None:
        self._ssl_context = ssl_context
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs["ssl_context"] = self._ssl_context
        return super().init_poolmanager(connections, maxsize, block, **pool_kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        proxy_kwargs["ssl_context"] = self._ssl_context
        return super().proxy_manager_for(proxy, **proxy_kwargs)

    def cert_verify(self, conn, url, verify, cert):
        # The context already owns verification settings and CA material.
        if cert:
            conn.cert_file = cert[0] if isinstance(cert, tuple) else cert
            if isinstance(cert, tuple) and len(cert) > 1:
                conn.key_file = cert[1]


def _build_requests_session() -> requests.Session:
    session = requests.Session()
    if not _is_frozen_windows():
        return session

    verify = os.environ.get("ATLAS_REQUESTS_VERIFY", "false").lower() in ("1", "true", "yes")
    if not verify:
        session.verify = False
        try:
            import urllib3

            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        except Exception:
            pass
        return session

    # Escape hatch for local diagnostics. The default keeps verification on.
    if os.environ.get("ATLAS_MEMORY_CA", "true").lower() not in ("1", "true", "yes"):
        return session

    try:
        import certifi
        import ssl

        context = ssl.create_default_context()
        ca_text = Path(certifi.where()).read_text(encoding="ascii")
        context.load_verify_locations(cadata=ca_text)
        session.mount("https://", _MemoryCAAdapter(context))
    except Exception:
        # Fall back to requests' default behavior; the caller will log/raise.
        return session
    return session


def _ensure_utf8_response(response: requests.Response) -> None:
    response.encoding = _DEFAULT_TEXT_ENCODING


def _merge_partial_json(buf: str) -> Dict[str, Any]:
    if not buf.strip():
        return {}
    try:
        return json.loads(buf)
    except json.JSONDecodeError:
        return {}


def _parse_sse_event(
    data: Dict[str, Any],
    state: Dict[str, Any],
    emit_stream: bool,
    text_delta_cb: Optional[Callable[[str], None]] = None,
) -> None:
    """累积 Anthropic Messages SSE 事件，更新 state。

    text_delta_cb：每次收到 text_delta 片段时同步回调一次(用于把流式 token 转发到 SSE/UI)。
    回调里抛任何异常都会被吞掉,避免业务路径污染解析。
    """
    et = data.get("type")
    if et == "content_block_start":
        idx = int(data["index"])
        cb = data["content_block"]
        cbt = cb["type"]
        if cbt == "text":
            state["blocks"][idx] = {"type": "text", "text": cb.get("text") or ""}
        elif cbt == "tool_use":
            state["blocks"][idx] = {
                "type": "tool_use",
                "id": cb["id"],
                "name": cb["name"],
                "input": cb.get("input") if isinstance(cb.get("input"), dict) else {},
                "_json_buf": "",
            }
    elif et == "content_block_delta":
        idx = int(data["index"])
        delta = data.get("delta") or {}
        dt = delta.get("type")
        block = state["blocks"].get(idx)
        if not block:
            return
        if dt == "text_delta" and block.get("type") == "text":
            piece = delta.get("text") or ""
            block["text"] = block.get("text", "") + piece
            if emit_stream and piece:
                print(piece, end="", flush=True)
            if text_delta_cb and piece:
                try:
                    text_delta_cb(piece)
                except Exception:
                    pass
        elif dt == "input_json_delta" and block.get("type") == "tool_use":
            block["_json_buf"] = block.get("_json_buf", "") + (delta.get("partial_json") or "")
    elif et == "content_block_stop":
        idx = int(data["index"])
        block = state["blocks"].get(idx)
        if block and block.get("type") == "tool_use":
            buf = block.pop("_json_buf", "")
            block["input"] = _merge_partial_json(buf) if buf else block.get("input", {})
    elif et == "message_delta":
        md = data.get("delta") or {}
        if "stop_reason" in md:
            state["stop_reason"] = md["stop_reason"]
        usage = md.get("usage")
        if usage:
            state["usage"] = usage
    elif et == "message_start":
        msg = data.get("message") or {}
        if msg.get("id"):
            state["id"] = msg["id"]
        if msg.get("model"):
            state["model"] = msg["model"]


def _consume_stream(
    response: requests.Response,
    emit_stream: bool,
    text_delta_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    _ensure_utf8_response(response)
    state: Dict[str, Any] = {
        "blocks": {},
        "stop_reason": "end_turn",
        "id": None,
        "model": None,
        "usage": None,
    }
    # 走字节流再手动 decode：requests 的 decode_unicode=True 会按 chunk decode，
    # 多字节字符跨 TCP 包边界时尾部字节会被 replace 成 � 导致丢字。
    # SSE 行尾是 \n（ASCII），按字节切行不会切坏 UTF-8 多字节序列。
    for raw_line in response.iter_lines(decode_unicode=False):
        if not raw_line:
            continue
        line = raw_line.decode("utf-8", errors="replace")
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            break
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        _parse_sse_event(data, state, emit_stream, text_delta_cb)

    if emit_stream:
        print()

    blocks_by_idx = sorted(state["blocks"].items(), key=lambda x: x[0])
    content: List[Dict[str, Any]] = [b for _, b in blocks_by_idx]

    out: Dict[str, Any] = {
        "type": "message",
        "role": "assistant",
        "content": content,
        "stop_reason": state.get("stop_reason") or "end_turn",
    }
    if state.get("id"):
        out["id"] = state["id"]
    if state.get("model"):
        out["model"] = state["model"]
    if state.get("usage"):
        out["usage"] = state["usage"]
    return out


class LLMClient:
    """LLM 客户端类"""

    def __init__(self) -> None:
        self.base_url = LLMConfig.get_base_url().rstrip("/")
        self.auth_token = LLMConfig.get_auth_token()
        self.model = LLMConfig.get_model()
        self.max_tokens = LLMConfig.get_max_tokens()
        self.timeout = LLMConfig.get_timeout()
        self.use_stream = LLMConfig.get_stream()
        self.stream_print = LLMConfig.get_stream_print()
        self.session = _build_requests_session()

    def _headers(self) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.auth_token}",
            "x-api-key": self.auth_token,
            "anthropic-version": "2023-06-01",
        }

    def call_api(
        self,
        messages: List[Dict[str, Any]],
        system: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        *,
        model: Optional[str] = None,
        stream: Optional[bool] = None,
        emit_stream_print: Optional[bool] = None,
        text_delta_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """
        调用 LLM API（Anthropic Messages 兼容）。

        Args:
            model: 单次覆盖 self.model(默认 MODEL_NAME)。桌面壳 per-会话模型选择走这条。
            text_delta_cb: 仅流式生效;每次收到 text_delta 片段时同步回调,
                          用于把 token 转发到 SSE/UI 等外部消费者。回调内异常被吞掉。

        Returns:
            非流式或与流式等价的 dict，至少包含 content、stop_reason。
        """
        use_stream = self.use_stream if stream is None else stream
        emit = self.stream_print if emit_stream_print is None else emit_stream_print
        active_model = model or self.model

        payload: Dict[str, Any] = {
            "model": active_model,
            "messages": messages,
            "max_tokens": max_tokens if max_tokens is not None else self.max_tokens,
            "stream": use_stream,
        }

        if system:
            payload["system"] = system

        if tools:
            payload["tools"] = tools

        url = f"{self.base_url}/v1/messages"

        # 日志只记 payload(已剥离 auth header),便于事后复现这一轮 LLM 看到了什么
        started = time.monotonic()

        def _emit(resp: Optional[Dict[str, Any]] = None, err: Optional[str] = None) -> None:
            llm_logger.log_call(
                request=payload,
                response=resp,
                error=err,
                duration_ms=(time.monotonic() - started) * 1000,
            )

        # LLMRequest 钩子：每次 LLM 调用之前触发（observer-only；高频，性能敏感）
        try:
            from managers.hook_manager import fire_hook, HookContext
            fire_hook(
                "LLMRequest",
                HookContext(
                    agent_role="lead",
                    llm_model=active_model,
                    message_count=len(messages),
                ),
            )
        except Exception:
            pass

        try:
            if not use_stream:
                response = self.session.post(
                    url,
                    headers=self._headers(),
                    json=payload,
                    timeout=self.timeout,
                )
                response.raise_for_status()
                _ensure_utf8_response(response)
                data = response.json()
                _emit(resp=data)
                self._fire_llm_response(data, started)
                return data

            response = self.session.post(
                url,
                headers=self._headers(),
                json=payload,
                timeout=self.timeout,
                stream=True,
            )
            response.raise_for_status()
            try:
                data = _consume_stream(response, emit_stream=emit, text_delta_cb=text_delta_cb)
            finally:
                response.close()
            _emit(resp=data)
            self._fire_llm_response(data, started)
            return data
        except Exception as e:
            _emit(err=f"{type(e).__name__}: {e}")
            raise

    def _fire_llm_response(self, data: Dict[str, Any], started: float) -> None:
        """LLM 调用成功后触发 LLMResponse 钩子。失败静默吞掉。"""
        try:
            from managers.hook_manager import fire_hook, HookContext
            usage = data.get("usage") or {}
            fire_hook(
                "LLMResponse",
                HookContext(
                    agent_role="lead",
                    llm_model=data.get("model") or self.model,
                    llm_stop_reason=str(data.get("stop_reason") or ""),
                    llm_input_tokens=int(usage.get("input_tokens", 0) or 0),
                    llm_output_tokens=int(usage.get("output_tokens", 0) or 0),
                    llm_duration_ms=int((time.monotonic() - started) * 1000),
                ),
            )
        except Exception:
            pass

    def create_message(
        self,
        messages: List[Dict[str, Any]],
        system: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        *,
        model: Optional[str] = None,
        text_delta_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """创建消息（别名）"""
        return self.call_api(
            messages, system, tools, max_tokens,
            model=model, text_delta_cb=text_delta_cb,
        )
