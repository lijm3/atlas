"""桌面壳入口:PyWebView + FastAPI 同进程。

启动流程:
1. 选一个随机空闲端口绑定 127.0.0.1
2. 在后台线程启 uvicorn(FastAPI)
3. 等后端 ``/health`` 就绪(避免窗口先开但页面加载报 ERR_CONNECTION_REFUSED)
4. 主线程调 ``webview.create_window`` 打开窗口指向 ``http://127.0.0.1:<port>/``
5. ``webview.start()`` 阻塞主线程直到窗口关

为什么 webview 必须在主线程:macOS 的 Cocoa / Windows 的 EdgeWebView2 都要求
UI 在主线程跑;反之 uvicorn 在子线程跑没有任何限制。
"""
from __future__ import annotations

import faulthandler
import http.client
import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

# Windows frozen 模式下 stdout/stderr 默认是 cp936(GBK),日志里的中文会变成 ??????。
# 在最早可能的位置(import 链触发 logging 之前)把流重配成 UTF-8。reconfigure 是
# Python 3.7+ 才有,失败时安静吞掉(例如 detached console / stdout 被重定向到管道)。
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

# Windows + PyInstaller + OpenSSL DLL 劫持修复在 scripts/rt_dll_priority.py
# (PyInstaller runtime_hook)处理——必须在所有 import 之前跑,否则 cryptography
# 的 _openssl.pyd 已经驻留错误的 libcrypto,再调 add_dll_directory 也回不来。
# 这里仅留注释提示,实际修复见 atlas.spec 的 runtime_hooks 配置。

# faulthandler:把 native 崩溃(SIGSEGV / Windows access violation)的 Python 堆栈
# 写到 exe 同目录的 atlas-crash.log。这种崩溃是 C 层导致的,普通 except 抓不到——
# 之前用户复现"发送消息后进程直接消失,无任何 Python 异常日志",就是这种情况。
# 必须在最早时刻 enable,且持有一个不会被 GC 的文件句柄。
_CRASH_LOG_HANDLE = None
try:
    if getattr(sys, "frozen", False):
        _crash_path = Path(sys.executable).parent / "atlas-crash.log"
    else:
        _crash_path = Path.cwd() / "atlas-crash.log"
    # 追加模式:多次崩溃保留历史;line buffering 让 OS 在崩溃前 flush
    _CRASH_LOG_HANDLE = open(_crash_path, "a", encoding="utf-8", buffering=1)
    _CRASH_LOG_HANDLE.write(f"\n=== atlas start pid={os.getpid()} at {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    _CRASH_LOG_HANDLE.flush()
    faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)
except Exception as _e:
    # 兜底:即便 crash log 打不开,也不要让程序起不来
    print(f"[atlas] faulthandler init failed: {_e}", file=sys.stderr)

import uvicorn
import webview
from webview.menu import Menu, MenuAction, MenuSeparator

# 让 ``python -m atlas.desktop`` 也能找到仓库根的同级包(config / core / agents / ...)
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from atlas.api.app import create_app
from config.settings import WORKDIR
from utils.logging_setup import setup_logging


logger = logging.getLogger("atlas.desktop")


def _install_exception_hooks() -> None:
    """把未捕获的 Python 异常(主线程 + 子线程)镜像到 crash log。

    faulthandler 抓 native 崩溃,这俩 hook 抓 Python 层未捕获异常——两者互补。
    """
    import traceback

    def _dump(prefix: str, exc_type, exc_value, exc_tb) -> None:
        if _CRASH_LOG_HANDLE is None:
            return
        try:
            _CRASH_LOG_HANDLE.write(f"\n--- {prefix} {time.strftime('%H:%M:%S')} ---\n")
            traceback.print_exception(exc_type, exc_value, exc_tb, file=_CRASH_LOG_HANDLE)
            _CRASH_LOG_HANDLE.flush()
        except Exception:
            pass

    _orig_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        _dump("unhandled main-thread exception", exc_type, exc_value, exc_tb)
        _orig_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    # threading.excepthook 是 Python 3.8+ 的 API
    if hasattr(threading, "excepthook"):
        _orig_thread_hook = threading.excepthook

        def _thread_hook(args):
            _dump(f"unhandled thread exception in {args.thread.name}", args.exc_type, args.exc_value, args.exc_traceback)
            _orig_thread_hook(args)

        threading.excepthook = _thread_hook


def _log_diagnostic_env() -> None:
    """启动时把可能影响 LLM/HTTPS 的环境变量记到 crash log,方便事后核对。"""
    if _CRASH_LOG_HANDLE is None:
        return
    try:
        keys = ["HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
                "ANTHROPIC_BASE_URL", "LLM_STREAM", "MODEL_NAME"]
        _CRASH_LOG_HANDLE.write("[env]\n")
        for k in keys:
            v = os.environ.get(k)
            if v is not None:
                _CRASH_LOG_HANDLE.write(f"  {k}={v}\n")
        _CRASH_LOG_HANDLE.write(f"  frozen={getattr(sys, 'frozen', False)}\n")
        _CRASH_LOG_HANDLE.write(f"  cwd={Path.cwd()}\n")
        _CRASH_LOG_HANDLE.flush()
    except Exception:
        pass

    # OpenSSL 自检探针(2026-06-01 加):确认进程加载到的是 _internal 里配套的
    # OpenSSL(应为 3.0.13),而不是 PATH 上 mysql 带的旧版(3.0.9)。
    # ``import ssl`` + ``create_default_context`` 会真实加载 libcrypto——若被不配套版本
    # 顶替,要么这里当场 native 自杀(crash log 停在"加载 OpenSSL ..."不再往下),
    # 要么版本号打出 3.0.9。两种都能一眼看出 rt_dll_priority 的 DLL 收窄是否生效。
    try:
        _CRASH_LOG_HANDLE.write("[selfcheck] 加载 OpenSSL ...\n")
        _CRASH_LOG_HANDLE.flush()
        import ssl
        ssl.create_default_context()
        _CRASH_LOG_HANDLE.write(f"[selfcheck] OpenSSL = {ssl.OPENSSL_VERSION}\n")
        _CRASH_LOG_HANDLE.flush()
    except Exception as e:
        try:
            _CRASH_LOG_HANDLE.write(f"[selfcheck] OpenSSL 自检异常: {e!r}\n")
            _CRASH_LOG_HANDLE.flush()
        except Exception:
            pass


_install_exception_hooks()
_log_diagnostic_env()


def _pick_free_port() -> int:
    """让操作系统挑一个空闲 TCP 端口;绑定 127.0.0.1 防外部可达。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_uvicorn(app, host: str, port: int) -> None:
    """子线程跑 uvicorn;log_level=warning 避免每次请求都打到 stdout 干扰窗口标题/console。"""
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.run()


def _wait_backend_ready(host: str, port: int, timeout: float = 8.0) -> bool:
    """轮询 ``/health`` 直到 200 或超时。

    用 stdlib ``http.client`` 直连而不是 requests,绕过环境变量里的 HTTP_PROXY
    (用户机器可能装 Clash / V2Ray:``HTTP_PROXY=127.0.0.1:7890`` 会让 requests
    把回环请求也送进代理,返 502)。``http.client`` 不读环境变量,纯直连。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        conn = http.client.HTTPConnection(host, port, timeout=0.3)
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            if resp.status == 200:
                resp.read()
                return True
        except (OSError, http.client.HTTPException):
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
        time.sleep(0.05)
    return False


def _initialize_workdir() -> None:
    """复用 REPL 模式的目录初始化逻辑。"""
    (WORKDIR / ".team" / "inbox").mkdir(parents=True, exist_ok=True)
    (WORKDIR / ".tasks").mkdir(exist_ok=True)
    (WORKDIR / "skills").mkdir(exist_ok=True)
    (WORKDIR / ".transcripts").mkdir(exist_ok=True)


# .env 模板:首次启动 / 缺 token 时往 exe 同目录写一份;空 token 让用户编辑
_ENV_TEMPLATE = """# atlas 桌面壳配置 — 编辑后保存,然后重启 atlas.exe

# 必填:Anthropic Messages 协议兼容网关的 token
ANTHROPIC_AUTH_TOKEN=

# 可选:网关 base url(默认 https://cngpt.net)
# ANTHROPIC_BASE_URL=https://cngpt.net

# 可选:模型名(取决于网关支持哪些)
# MODEL_NAME=gpt-5.4

# 可选:LLM 调用是否走 SSE 流式(默认 true)
# LLM_STREAM=true
"""


def _ensure_env_template() -> Path | None:
    """frozen 模式下,如果 exe 同目录没 .env,自动生成模板。

    返回写入的路径(便于在缺 token 时把路径回显给用户);如果 .env 已存在 / 写入失败返回 None。
    """
    if not getattr(sys, "frozen", False):
        return None
    exe_dir = Path(sys.executable).parent
    env_path = exe_dir / ".env"
    if env_path.exists():
        return None
    try:
        env_path.write_text(_ENV_TEMPLATE, encoding="utf-8")
        return env_path
    except OSError as e:
        logger.warning("[atlas] 写 .env 模板失败: %s", e)
        return None


def _build_menu(window) -> list[Menu]:
    """构建顶部菜单(编辑/帮助)。

    webview 6.x 的 Menu API 在 Windows EdgeChromium / macOS Cocoa 都支持。
    回调里只调 ``window.evaluate_js``,JS 侧可以监听 ``window.atlasMenu`` 事件做后续动作。
    """

    def _eval(js: str):
        # PyWebView 在窗口未就绪时调 evaluate_js 会抛——所以 try/except 兜底
        try:
            window.evaluate_js(js)
        except Exception as e:
            logger.warning("[menu] evaluate_js failed: %s", e)

    def _new_task():
        _eval("window.dispatchEvent(new CustomEvent('atlas:new-task'))")

    def _open_workdir():
        _eval(f"window.dispatchEvent(new CustomEvent('atlas:reveal-workdir', {{detail:{{path: {str(WORKDIR)!r}}}}}))")

    def _about():
        _eval(
            "window.dispatchEvent(new CustomEvent('atlas:about', "
            "{detail:{name:'atlas',version:'0.1.0',url:'https://github.com/'}}))"
        )

    def _docs():
        _eval("window.open('https://github.com/anthropics/claude-code', '_blank')")

    return [
        Menu("编辑", [
            MenuAction("新建任务", _new_task),
            MenuSeparator(),
            MenuAction("打开工作目录", _open_workdir),
        ]),
        Menu("帮助", [
            MenuAction("关于 atlas", _about),
            MenuAction("文档", _docs),
        ]),
    ]


def main(host: str = "127.0.0.1", port: Optional[int] = None) -> None:
    """启动桌面壳。"""
    _initialize_workdir()
    # frozen 模式下 console 可能看不到完整堆栈(用户关窗后 stderr 消失),
    # 同步写文件日志方便事后排查;开发模式不写,避免污染 cwd。
    log_file = ""
    if getattr(sys, "frozen", False):
        log_file = str(WORKDIR / "atlas.log")
    setup_logging(level="INFO", log_file=log_file)

    # 首次启动:在 exe 同目录写 .env 模板(用户后续可编辑)。
    # 注意:settings 模块已经在 import 时跑过 _load_env_files,这次写出的模板
    # 要等用户编辑并重启才生效——所以缺 token 时下面要直接退出引导用户。
    generated = _ensure_env_template()
    if generated is not None:
        print(f"[atlas] 已在 {generated} 生成 .env 模板,请填入 ANTHROPIC_AUTH_TOKEN 后重启。")

    # 启动前主动检查 token:缺就退出,让用户去填 .env。否则等到首次发消息才暴露成 500。
    try:
        from config.settings import LLMConfig
        LLMConfig.get_auth_token()
    except ValueError:
        env_hint = ""
        if getattr(sys, "frozen", False):
            env_hint = f"\n请编辑 {Path(sys.executable).parent / '.env'} 填入 ANTHROPIC_AUTH_TOKEN 后重启。"
        print(f"[atlas] 启动失败:ANTHROPIC_AUTH_TOKEN 未配置。{env_hint}", file=sys.stderr)
        _hold_window_on_frozen()
        sys.exit(1)

    actual_port = port or _pick_free_port()
    app = create_app()

    server_thread = threading.Thread(
        target=_run_uvicorn,
        args=(app, host, actual_port),
        daemon=True,
        name="atlas-uvicorn",
    )
    server_thread.start()

    base = f"http://{host}:{actual_port}"
    if not _wait_backend_ready(host, actual_port):
        print(f"[atlas] 后端在 8s 内没起来,放弃启动窗口。base={base}", file=sys.stderr)
        sys.exit(1)

    print(f"[atlas] 后端已就绪 → {base}")
    window = webview.create_window(
        title="atlas — Coding Agent (BETA)",
        url=base + "/",
        width=1280,
        height=820,
        min_size=(960, 640),
    )
    # debug=False:右键菜单/devtools 关;开发期可临时改 True
    # menu 不挂在 window 上而是 start 的全局参数(pywebview 设计如此)
    webview.start(debug=False, menu=_build_menu(window))


def _is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def _hold_window_on_frozen() -> None:
    if _is_frozen():
        try:
            input("\n按 Enter 键退出...")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    try:
        main()
    except ValueError as e:
        msg = str(e)
        print(f"\n[atlas] 启动失败:{msg}", file=sys.stderr)
        if "ANTHROPIC_AUTH_TOKEN" in msg:
            print(
                "\n请在 exe 同目录下创建 .env 文件,内容示例:\n"
                "  ANTHROPIC_AUTH_TOKEN=你的 token\n"
                "  ANTHROPIC_BASE_URL=https://cngpt.net   (可选)\n"
                "  MODEL_NAME=gpt-5.4                      (可选)\n",
                file=sys.stderr,
            )
        _hold_window_on_frozen()
        sys.exit(1)
    except Exception:
        import traceback
        print("\n[atlas] 启动时发生未预期错误:", file=sys.stderr)
        traceback.print_exc()
        _hold_window_on_frozen()
        sys.exit(1)
