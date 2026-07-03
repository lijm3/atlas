# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['E:\\AIAgent\\atlas\\atlas\\desktop.py'],
    pathex=[],
    binaries=[('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\ffi.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\libcrypto-3-x64.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\libssl-3-x64.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\libexpat.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\sqlite3.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\libbz2.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\liblzma.dll', '.'), ('D:\\LenovoSoftstore\\Install\\miniconda3\\envs\\python312\\Library\\bin\\zlib.dll', '.')],
    datas=[('roles', 'roles'), ('skills', 'skills'), ('hooks', 'hooks'), ('docs', 'docs'), ('frontend\\dist', 'frontend\\dist')],
    hiddenimports=['uvicorn.lifespan.on', 'uvicorn.lifespan.off', 'uvicorn.protocols.http.h11_impl', 'uvicorn.protocols.websockets.websockets_impl', 'uvicorn.loops.auto', 'webview.platforms.edgechromium', 'webview.platforms.winforms', 'webview.platforms.mshtml', 'webview.menu'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['E:\\AIAgent\\atlas\\scripts\\rt_dll_priority.py'],
    excludes=['tkinter', 'matplotlib', 'numpy', 'pandas'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='atlas',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='atlas',
)
