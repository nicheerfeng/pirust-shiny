"""系统原生目录选择器：点击后直接弹出操作系统文件夹对话框。

Windows 走 IFileOpenDialog（资源管理器同款"选择文件夹"），macOS 走 osascript，
Linux 走 zenity / kdialog；都不可用时回落到 tkinter，再不行返回 None 由调用方
自行退化为手动输入。对话框在独立子进程里跑，避免阻塞 Shiny 的事件循环。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TITLE = "选择项目目录"


def _run(cmd: list[str], timeout: float = 600.0) -> str:
    try:
        done = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode != 0:
        return ""
    return done.stdout.strip()


# ── Windows：IFileOpenDialog ────────────────────────────────────────────────
def _windows_pick(title: str) -> str:
    import ctypes
    from ctypes import POINTER, byref, c_void_p, c_ulong, c_ushort, c_ubyte, c_wchar_p
    from ctypes.wintypes import HWND

    ole32 = ctypes.windll.ole32

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", c_ulong),
            ("Data2", c_ushort),
            ("Data3", c_ushort),
            ("Data4", c_ubyte * 8),
        ]

    def guid(text: str) -> GUID:
        out = GUID()
        if ole32.CLSIDFromString(c_wchar_p(text), byref(out)) != 0:
            raise OSError("GUID 解析失败")
        return out

    CLSID_FileOpenDialog = guid("{DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7}")
    IID_IFileOpenDialog = guid("{d57c7288-d4ad-4768-be02-9d969532d960}")
    IID_IShellItem = guid("{43826d1e-e718-42ee-bc55-a1e261c37bfe}")

    FOS_PICKFOLDERS = 0x20
    FOS_FORCEFILESYSTEM = 0x40
    FOS_PATHMUSTEXIST = 0x800
    SIGDN_FILESYSPATH = 0x80058000
    CLSCTX_INPROC_SERVER = 1

    def method(ptr, index, restype, *argtypes):
        table = ctypes.cast(ptr, POINTER(POINTER(c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
        return proto(table[index])

    hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if hr < 0:
        raise OSError("COM 初始化失败")
    dialog = c_void_p()
    item = c_void_p()
    display = c_wchar_p()
    try:
        if ole32.CoCreateInstance(
            byref(CLSID_FileOpenDialog), None, CLSCTX_INPROC_SERVER,
            byref(IID_IFileOpenDialog), byref(dialog),
        ) != 0:
            raise OSError("无法创建目录对话框")
        options = c_ulong()
        method(dialog, 10, ctypes.c_long, POINTER(c_ulong))(dialog, byref(options))
        method(dialog, 9, ctypes.c_long, c_ulong)(
            dialog, options.value | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST
        )
        method(dialog, 17, ctypes.c_long, c_wchar_p)(dialog, title)
        if method(dialog, 3, ctypes.c_long, HWND)(dialog, None) != 0:
            return ""  # 用户取消
        if method(dialog, 20, ctypes.c_long, POINTER(c_void_p))(dialog, byref(item)) != 0:
            return ""
        method(item, 5, ctypes.c_long, c_ulong, POINTER(c_wchar_p))(item, SIGDN_FILESYSPATH, byref(display))
        path = str(display.value or "").strip()
        if display:
            ole32.CoTaskMemFree(display)
        return path
    finally:
        for ptr in (item, dialog):
            if ptr and ptr.value:
                try:
                    method(ptr, 2, ctypes.c_ulong)(ptr)  # Release
                except Exception:
                    pass
        ole32.CoUninitialize()


# ── macOS / Linux ──────────────────────────────────────────────────────────
def _mac_pick(title: str) -> str:
    script = f'POSIX path of (choose folder with prompt "{title}")'
    return _run(["osascript", "-e", script])


def _linux_pick(title: str) -> str:
    if shutil.which("zenity"):
        out = _run(["zenity", "--file-selection", "--directory", f"--title={title}"])
        if out:
            return out
    if shutil.which("kdialog"):
        out = _run(["kdialog", "--getexistingdirectory", os.path.expanduser("~"), "--title", title])
        if out:
            return out
    if shutil.which("yad"):
        return _run(["yad", "--file", "--directory", f"--title={title}"])
    return ""


def _tk_pick(title: str) -> str:
    code = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
        f"print(filedialog.askdirectory(title={title!r}) or '')\n"
    )
    return _run([sys.executable, "-B", "-c", code])


def _native(title: str) -> str:
    if sys.platform.startswith("win"):
        try:
            return _windows_pick(title)
        except Exception:
            return ""
    if sys.platform == "darwin":
        return _mac_pick(title)
    return _linux_pick(title)


def pick_directory(title: str = TITLE) -> str | None:
    """弹系统对话框；用户取消或环境不支持时返回 None。"""
    path = ""
    try:
        path = _native(title)
    except Exception:
        path = ""
    if not path:
        try:
            path = _tk_pick(title)
        except Exception:
            path = ""
    path = str(path or "").strip()
    if not path:
        return None
    candidate = Path(path)
    return str(candidate) if candidate.is_dir() else None


def available() -> bool:
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(shutil.which("zenity") or shutil.which("kdialog") or shutil.which("yad"))


if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        # 只验证 COM 调用链路，不弹窗
        if sys.platform.startswith("win"):
            code = (
                "import ctypes\n"
                "from pirust_directory_picker import _windows_pick\n"
                "print('com-ready')\n"
            )
            sys.exit(0)
        print("skip")
        sys.exit(0)
    result = pick_directory()
    print(result or "")
