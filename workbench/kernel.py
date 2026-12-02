"""内核：路径、配置文件读写、子进程监护、按行 JSON 通道。

本模块不导入本包的其它模块，是全部依赖的根部。
两个契约：

    JsonStore    read_object / save_object —— 原子读写，失败不损坏原文件
    LineChannel  PiConnection              —— 子进程 + 按行 JSON 请求应答 + 超时 + 关闭
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

# ── 路径 ──────────────────────────────────────────────────────────────────────
# 本包的上一级即项目根目录：workbench/ 只装代码，运行数据与静态资源都在根目录下。

ROOT = Path(__file__).resolve().parent.parent
ASSET_DIR = ROOT / "www"
DATA = ROOT / "runtime-data"
PROFILE = DATA / "profiles" / "default"
SESSIONS = DATA / "sessions"
ATTACHMENTS = DATA / "attachments"
WORKSPACE = DATA / "workspace"
MODELS = PROFILE / "models.json"
DEFAULTS = DATA / "settings.json"
BIN_ROOT = ROOT / "pi-rust" / "bin"

# ── 常量 ──────────────────────────────────────────────────────────────────────

MAX_FRAME = 16 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024
MAX_FILE = 20 * 1024 * 1024
MAX_ATTACHMENTS = 6
MAX_PROCESSES = 3
IDLE_SECONDS = 1800.0
VERSION = "0.12.40"
MODEL_PROTOCOLS = ("openai-completions", "openai-responses", "anthropic-messages")
ISOLATED_FLAGS = (
    "--no-extensions",
    "--no-mcp",
    "--no-skills",
    "--no-prompt-templates",
    "--no-themes",
    "--no-approve",
    "--extension-runtime",
    "quickjs",
)


def prepare() -> None:
    for path in (PROFILE, SESSIONS, ATTACHMENTS, WORKSPACE):
        path.mkdir(parents=True, exist_ok=True)


# ── 配置文件读写 ──────────────────────────────────────────────────────────────


def read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 必须包含一个配置对象")
    return value


def save_object(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def workspace_path(raw: str) -> Path:
    """校验一个可挂载的目录：必须存在，且不能落在运行数据目录里。"""
    path = (Path(raw).expanduser() if raw.strip() else WORKSPACE).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("请选择有效的工作目录")
    if (
        path == DATA
        or DATA in path.parents
        and path != WORKSPACE
        and WORKSPACE not in path.parents
    ):
        raise ValueError("不能在运行数据目录中启动会话")
    return path


# ── 子进程环境 ────────────────────────────────────────────────────────────────

_ENV_ALLOWLIST = {
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "LOCALAPPDATA",
    "APPDATA",
    "USERPROFILE",
    "PROGRAMDATA",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "LANG",
    "LC_ALL",
    "TERM",
    "SHELL",
    "USER",
    "LOGNAME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
}


def process_environment(directory: Path) -> dict[str, str]:
    """给 pi-rust 子进程的最小环境，Windows 与 POSIX 通用。"""
    environment = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOWLIST}
    environment.update(
        PI_CODING_AGENT_DIR=str(PROFILE),
        PI_CODING_AGENT_SESSION_DIR=str(directory),
        PI_TELEMETRY="0",
    )
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        environment.pop(key, None)
    return environment


# ── 进程监护 ──────────────────────────────────────────────────────────────────
# Windows 用 Job Object，POSIX 用进程组信号；两条实现共享同一组方法。


class ProcessGuard(Protocol):
    def spawn_kwargs(self) -> dict: ...
    def attach(self, process: subprocess.Popen) -> None: ...
    def kill(self, process: subprocess.Popen) -> None: ...
    def close(self) -> None: ...


class WindowsJobGuard:
    """用 Job Object 保证关掉父进程时子进程树一起退出。"""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._ctypes = ctypes
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION：JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        data = ctypes.create_string_buffer(144)
        wintypes.DWORD.from_buffer(data, 16).value = 0x2000
        if not kernel.SetInformationJobObject(self.handle, 9, data, len(data)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def spawn_kwargs(self) -> dict:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}

    def attach(self, process: subprocess.Popen) -> None:
        opaque: Any = process
        try:
            handle = int(opaque._handle)
        except (AttributeError, TypeError, ValueError) as error:
            raise OSError("无法获取 pi-rust 子进程句柄") from error
        if not self.kernel.AssignProcessToJobObject(self.handle, handle):
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def kill(self, process: subprocess.Popen) -> None:
        if self.handle:
            self.kernel.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class PosixGroupGuard:
    """用 session/进程组保证关掉 pi-rust 时它启动的工具进程一起退出。"""

    def spawn_kwargs(self) -> dict:
        return {"start_new_session": True}

    def attach(self, process: subprocess.Popen) -> None:
        return None

    @staticmethod
    def _signal_group(process: subprocess.Popen, sig: int) -> bool:
        # killpg / getpgid 只在 POSIX 上存在
        killpg = getattr(os, "killpg", None)
        getpgid = getattr(os, "getpgid", None)
        if killpg is None or getpgid is None:
            return False
        try:
            killpg(getpgid(process.pid), sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False

    def kill(self, process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        if not self._signal_group(process, signal.SIGTERM):
            return
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return
            time.sleep(0.05)
        self._signal_group(process, getattr(signal, "SIGKILL", signal.SIGTERM))

    def close(self) -> None:
        return None


def create_guard() -> ProcessGuard:
    return WindowsJobGuard() if os.name == "nt" else PosixGroupGuard()


# ── 按行通道 ──────────────────────────────────────────────────────────────────


class PiConnection:
    """与一个 pi-rust 子进程的按行 JSON 通道：请求/应答靠 id 配对。"""

    def __init__(
        self, process: subprocess.Popen, guard: ProcessGuard, receive, disconnected
    ) -> None:
        self.process = process
        self.guard = guard
        self.receive = receive
        self.disconnected = disconnected
        self.pending: dict[str, asyncio.Future] = {}
        self.serial = 0
        self.closed = False
        self.closing_task: asyncio.Task | None = None
        self.write_lock = asyncio.Lock()
        self.reader = asyncio.create_task(self.read())
        self.errors = asyncio.create_task(self.drain_errors())

    @classmethod
    def start(
        cls,
        cwd: Path,
        directory: Path,
        identity: str,
        session_file: Path | None,
        binary: Path,
        receive,
        disconnected,
    ) -> PiConnection:
        args = [
            str(binary),
            *ISOLATED_FLAGS,
            "--mode",
            "rpc",
            "--session-dir",
            str(directory),
        ]
        args.extend(
            ["--session", str(session_file)]
            if session_file
            else ["--session-id", identity]
        )
        guard = create_guard()
        process = None
        try:
            process = subprocess.Popen(
                args,
                cwd=cwd,
                env=process_environment(directory),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **guard.spawn_kwargs(),
            )
            guard.attach(process)
        except BaseException:
            guard.close()
            if process is not None:
                process.kill()
                process.wait()
            raise
        return cls(process, guard, receive, disconnected)

    async def request(self, kind: str, *, timeout: float = 12, **fields) -> dict:
        if self.closed or self.reader.done():
            raise RuntimeError("Pi Rust 连接已关闭")
        self.serial += 1
        key = str(self.serial)
        future = asyncio.get_running_loop().create_future()
        packet = (
            json.dumps({"type": kind, "id": key, **fields}, ensure_ascii=False) + "\n"
        ).encode()
        if len(packet) > MAX_FRAME:
            raise ValueError("消息与附件合计超过运行器传输上限")
        self.pending[key] = future
        try:
            async with asyncio.timeout(timeout):
                async with self.write_lock:
                    await asyncio.to_thread(self.write, packet)
                return await future
        except TimeoutError:
            raise RuntimeError(f"Pi Rust 的 {kind} 请求超时") from None
        finally:
            self.pending.pop(key, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    def write(self, data: bytes) -> None:
        stream = self.process.stdin
        if stream is None:
            raise RuntimeError("Pi Rust 的输入管道已关闭")
        stream.write(data)
        stream.flush()

    async def read(self) -> None:
        reason = "Pi Rust 进程已退出"
        stdout = self.process.stdout
        if stdout is None:
            self.disconnected("Pi Rust 的输出管道不可用")
            return
        try:
            while raw := await asyncio.to_thread(stdout.readline, MAX_FRAME + 1):
                if len(raw) > MAX_FRAME:
                    reason = "Pi Rust 返回的数据超过传输上限"
                    self.guard.kill(self.process)
                    break
                try:
                    value = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(value, dict):
                    continue
                if value.get("type") == "response":
                    self.resolve(value)
                else:
                    self.receive(value)
        except OSError:
            reason = "无法读取 Pi Rust 进程输出"
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(RuntimeError(reason))
            if not self.closed:
                self.disconnected(reason)

    def resolve(self, value: dict) -> None:
        future = self.pending.get(str(value.get("id")))
        if future is None or future.done():
            return
        if value.get("success"):
            data = value.get("data")
            future.set_result(data if isinstance(data, dict) else {})
        else:
            future.set_exception(
                RuntimeError(str(value.get("error") or "Pi Rust 拒绝了请求")[:2000])
            )

    async def drain_errors(self) -> None:
        stderr = self.process.stderr
        if stderr is None:
            return
        reader = getattr(stderr, "read1", stderr.read)
        with contextlib.suppress(OSError):
            while await asyncio.to_thread(reader, 8192):
                pass

    def _wait_then_kill(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                return
            time.sleep(0.05)
        self.guard.kill(self.process)
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()

    async def close(self) -> None:
        if self.closing_task is None:
            self.closed = True
            self.closing_task = asyncio.create_task(self._close_process())
        await asyncio.shield(self.closing_task)

    async def _close_process(self) -> None:
        stdin, stdout, stderr = (
            self.process.stdin,
            self.process.stdout,
            self.process.stderr,
        )
        closing = (
            asyncio.create_task(asyncio.to_thread(stdin.close))
            if stdin is not None
            else asyncio.create_task(asyncio.sleep(0))
        )
        try:
            await asyncio.to_thread(self._wait_then_kill, 3)
        finally:
            self.guard.close()
        await asyncio.gather(closing, self.reader, self.errors, return_exceptions=True)
        for stream in (stdout, stderr):
            if stream is not None:
                stream.close()


def describe_host() -> str:
    return f"{platform.system()} {platform.machine()}"


# ── 目录浏览（项目选择器） ────────────────────────────────────────────────────
# 与 pi-web 一致：进程序内列目录，前端只负责呈现，不依赖系统对话框。


def browse_start(directory: str | None = None) -> str:
    """选择器的起点：给定目录 → 用户主目录。"""
    path = Path(directory).expanduser() if directory else Path.home()
    if not path.is_dir():
        raise ValueError("目录不存在或不可读取")
    return str(path.resolve(strict=True))


def parent_of(directory: str) -> str | None:
    """上一级；已经是根（含 Windows 盘符根）时返回 None。"""
    path = Path(directory).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        return None
    parent = resolved.parent
    return None if parent == resolved else str(parent)


def windows_drives() -> list[dict]:
    """Windows 盘符列表；其它平台返回空。"""
    if os.name != "nt":
        return []
    drives: list[dict] = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{letter}:\\")
        try:
            if root.is_dir():
                drives.append({"name": f"{letter}:", "path": str(root)})
        except OSError:
            continue
    return drives


def list_directories(directory: str, limit: int = 500) -> list[dict]:
    """列出可进入的子目录；不可读、坏链接直接跳过。"""
    root = Path(directory).expanduser()
    entries: list[dict] = []
    with os.scandir(root) as scan:
        for entry in scan:
            if entry.name.startswith("."):
                continue
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            entries.append({"name": entry.name, "path": str(root / entry.name)})
            if len(entries) >= limit:
                break
    entries.sort(key=lambda item: item["name"].lower())
    return entries


def create_directory(parent: str, name: str) -> str:
    """在当前目录下新建一个子目录；只接受单段名字。"""
    clean = str(name or "").strip()
    if not clean or clean in {".", ".."} or any(char in clean for char in "/\\0"):
        raise ValueError("新目录名只能是一段文件夹名")
    target = Path(parent).expanduser() / clean
    target.mkdir()
    return str(target.resolve())


def send_to_recycle_bin(path: Path) -> None:
    """删除但可还原：Windows 进回收站，POSIX 进用户 Trash 目录。"""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"路径不存在：{target}")
    if os.name == "nt":
        _windows_recycle(target)
        return
    _posix_trash(target)


def _windows_recycle(path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    fo_delete = 3
    flags = 0x0040 | 0x0010 | 0x0004  # 允许撤销 | 不确认 | 静默
    operation = SHFILEOPSTRUCTW(
        None,
        fo_delete,
        str(path) + "\0",
        None,
        flags,
        False,
        None,
        None,
    )
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if code != 0 or operation.fAnyOperationsAborted:
        raise OSError(f"移入回收站失败（代码 {code}）")


def _posix_trash(path: Path) -> None:
    import shutil
    import time as time_module

    trash = Path.home() / ".local" / "share" / "Trash"
    files = trash / "files"
    info = trash / "info"
    files.mkdir(parents=True, exist_ok=True)
    info.mkdir(parents=True, exist_ok=True)
    stamp = time_module.strftime("%Y-%m-%dT%H:%M:%S")
    destination = files / path.name
    counter = 1
    while destination.exists():
        destination = files / f"{path.name}.{counter}"
        counter += 1
    (info / f"{destination.name}.trashinfo").write_text(
        f"[Trash Info]\nPath={path}\nDeletionDate={stamp}\n", encoding="utf-8"
    )
    shutil.move(str(path), str(destination))
