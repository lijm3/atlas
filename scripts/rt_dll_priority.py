"""PyInstaller runtime hook — 让 Python 用上 _internal 里配套的 OpenSSL。

由 atlas.spec 的 ``runtime_hooks=`` 注册;PyInstaller 在解冻 PYZ 之后、
任何 Python 代码 import 之前自动跑本文件。

## 现象(2026-05-27 首发,2026-05-30 抓到明文)

用户机器 PATH 上有多处 libcrypto-3-x64.dll(miniconda / mysql / tesseract 等)。
atlas.exe 启动后,发消息 / 或 teammate 后台线程自动认领 .tasks 里的遗留任务时,
进程瞬间消失,stderr 打印:

    OPENSSL_Uplink(...): no OPENSSL_Applink

exit code=1。这是 OpenSSL 主动调 ExitProcess 自杀,不是 segfault 信号——所以
faulthandler / sys.excepthook 都抓不到,atlas.log 只停在 "Starting new HTTPS
connection",看不到任何异常。

根因:Python 标准库 _ssl.pyd / _hashlib.pyd **动态依赖** libcrypto-3-x64.dll
(urllib3 的 HTTPS 就走 _ssl.pyd)。frozen 运行时 Windows 按 DLL 搜索顺序找到了
PATH 上别的软件(mysql 等)装的、与 _ssl.pyd build 不配套的 libcrypto,调用即自杀。

## 走过的弯路

1. ❌ 只改 PATH / add_dll_directory → 不够:目标 DLL 可能已被"已加载同名复用",
   或被 exe 同目录(弯路#2)抢先。
2. ❌ atlas.spec 用 _hoist_openssl_dlls 把 DLL 复制到 exe 同目录(DLL 搜索第 1
   优先级)→ 当时 cryptography 还是 conda 动态链接版,这一步把某份 libcrypto 钉到
   最高优先级,反而让 cryptography 的 _rust.pyd 也找到不配套版本,继续 Applink 失败。
3. ❌ 排除 cryptography → paramiko 硬依赖,起不来。

## 最终方案(2026-05-30 落地,两步配合,缺一不可)

① cryptography 换成 PyPI 官方 cp37-abi3 **静态链接** wheel —— _rust.pyd 自带 OpenSSL,
   PE 导入表不再有 libcrypto-3-x64.dll。命令:
     pip install --force-reinstall --no-deps --only-binary=:all: cryptography==41.0.7
   这一步**解除了弯路#2 的副作用**:cryptography 不再争抢外部 libcrypto,于是下面的
   预加载才安全(否则会把某个版本钉死,再次喂给 _rust.pyd 不配套版本)。

② 本文件抢先用 ctypes 预加载 _internal 里**配套**的 libcrypto/libssl —— 让进程内
   第一份(也是唯一一份)libcrypto 就是和 _ssl.pyd 同源的 conda build。Windows 对
   同名 DLL "一旦加载即复用",所以 _ssl / _hashlib 之后直接用这份,不再按 PATH 抓
   mysql 等的不配套版本。

注意:① 和 ② **缺一不可**。只做①,_ssl.pyd 仍按 PATH 抓错版本闪退;只做②而 cryptography
还是动态版,则又踩回弯路#2。改打包流程时务必同时保持这两点。详见 atlas.spec 注释。
"""
import os
import sys

if sys.platform == "win32":
    _meipass = getattr(sys, "_MEIPASS", None)
    if _meipass and os.path.isdir(_meipass):
        import ctypes

        # ① 釜底抽薪:把整条 PATH 从 DLL 搜索链里摘掉(2026-06-01 加)。
        # SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS) 之后,后续所有
        # LoadLibrary / 隐式依赖解析只在 {exe 目录, AddDllDirectory 注册的目录, System32}
        # 里找——PATH 上 mysql / conda Library/bin / mingw 等处那些**同名但不配套**的
        # libcrypto-3-x64.dll(实测 mysql 带的是旧的 OpenSSL 3.0.9)再也搜不到,
        # _ssl.pyd / _hashlib.pyd / cryptography._rust 只会命中 _internal 里配套的 3.0.13。
        # 这才是 "OPENSSL_Uplink: no OPENSSL_Applink → ExitProcess 自杀" 的根治手段;
        # 之前只靠下面 ③ 的 ctypes 预加载不够稳(时机 / 静默失败都可能让 PATH 抢先)。
        _LOAD_LIBRARY_SEARCH_DEFAULT_DIRS = 0x00001000
        try:
            ctypes.windll.kernel32.SetDefaultDllDirectories(_LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)
        except Exception:
            # 老系统缺这个 API(需 Win7+KB2533623);失败就退回靠 ② + ③ 兜底。
            pass

        # ② 把 _internal 注册为受信 DLL 目录(配合 ① 的 DEFAULT_DIRS 生效)。
        try:
            os.add_dll_directory(_meipass)
        except (AttributeError, OSError):
            pass
        # PATH 仍前置 _internal(对子进程 / 显式按 PATH 查找有用;DLL 隐式搜索已由 ① 接管)。
        os.environ["PATH"] = _meipass + os.pathsep + os.environ.get("PATH", "")

        # ③ 双保险:抢先把配套的 libcrypto/libssl 钉进进程(见上文最终方案②)。
        # 顺序要紧——libssl 依赖 libcrypto,必须先加载 libcrypto。
        for _dll in ("libcrypto-3-x64.dll", "libssl-3-x64.dll"):
            _p = os.path.join(_meipass, _dll)
            if os.path.isfile(_p):
                try:
                    ctypes.WinDLL(_p)
                except OSError:
                    pass
