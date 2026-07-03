#!/usr/bin/env python
"""Build atlas with PyInstaller.

Outputs:
  dist/atlas/atlas.exe in onedir mode by default.

Examples:
  python scripts/build.py
  python scripts/build.py --windowed
  python scripts/build.py --onefile
  python scripts/build.py --clean
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SEP = os.pathsep


CONDA_DLLS = (
    "ffi.dll",
    "libcrypto-3-x64.dll",
    "libssl-3-x64.dll",
    "libexpat.dll",
    "sqlite3.dll",
    "libbz2.dll",
    "liblzma.dll",
    "zlib.dll",
)


def ensure_pyinstaller() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("[build] PyInstaller not found, installing...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller>=6.0"])


def clean() -> None:
    for name in ("build", "dist"):
        path = ROOT / name
        if path.exists():
            print(f"[build] removing {path}")
            shutil.rmtree(path)

    # Keep the checked-in spec; remove only transient specs.
    for spec in ROOT.glob("*.spec"):
        if spec.name == "atlas.spec":
            continue
        print(f"[build] removing {spec}")
        spec.unlink()


def conda_binary_args() -> list[str]:
    library_bin = Path(sys.prefix) / "Library" / "bin"
    if not library_bin.exists():
        return []

    args: list[str] = []
    for name in CONDA_DLLS:
        dll = library_bin / name
        if dll.exists():
            args.extend(["--add-binary", f"{dll}{SEP}."])
    return args


def build(onefile: bool = False, windowed: bool = False) -> None:
    frontend_dist = ROOT / "frontend" / "dist"
    if not frontend_dist.exists():
        raise SystemExit(
            "[build] frontend/dist not found. Run `cd frontend && npm install && npm run build` first."
        )

    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--windowed" if windowed else "--console",
        "--onefile" if onefile else "--onedir",
        "--name",
        "atlas",
        "--add-data",
        f"roles{SEP}roles",
        "--add-data",
        f"skills{SEP}skills",
        "--add-data",
        f"hooks{SEP}hooks",
        "--add-data",
        f"docs{SEP}docs",
        "--add-data",
        f"frontend{os.sep}dist{SEP}frontend{os.sep}dist",
        *conda_binary_args(),
        "--runtime-hook",
        str(ROOT / "scripts" / "rt_dll_priority.py"),
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "uvicorn.lifespan.off",
        "--hidden-import",
        "uvicorn.protocols.http.h11_impl",
        "--hidden-import",
        "uvicorn.protocols.websockets.websockets_impl",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "webview.platforms.edgechromium",
        "--hidden-import",
        "webview.platforms.winforms",
        "--hidden-import",
        "webview.platforms.mshtml",
        "--hidden-import",
        "webview.menu",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "pandas",
        str(ROOT / "atlas" / "desktop.py"),
    ]

    print("[build] running PyInstaller...")
    print(f"  cwd: {ROOT}")
    print(f"  cmd: {' '.join(args)}")
    subprocess.check_call(args, cwd=ROOT)

    if onefile:
        out = ROOT / "dist" / ("atlas.exe" if os.name == "nt" else "atlas")
    else:
        out = ROOT / "dist" / "atlas" / ("atlas.exe" if os.name == "nt" else "atlas")

    print(f"[build] done -> {out}")
    if out.exists():
        size_mb = out.stat().st_size / (1024 * 1024)
        print(f"[build] size: {size_mb:.1f} MB")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build atlas with PyInstaller")
    parser.add_argument("--onefile", action="store_true", help="Build a single exe")
    parser.add_argument("--windowed", action="store_true", help="Hide the console window")
    parser.add_argument("--clean", action="store_true", help="Remove build/ and dist/ first")
    args = parser.parse_args()

    ensure_pyinstaller()
    if args.clean:
        clean()
    build(onefile=args.onefile, windowed=args.windowed)


if __name__ == "__main__":
    main()
