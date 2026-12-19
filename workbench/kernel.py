"""内核：路径、沙箱校验、配置文件读写、子进程监护、按行 JSON 通道。

本模块不导入本包的其它模块，是全部依赖的根部。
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

# ── 路径与配置 ────────────────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parent.parent
ASSET_DIR = ROOT / "www"
DATA = ROOT / "runtime-data"
PROFILE = DATA / "profiles" / "default"
SESSIONS = DATA / "sessions"
ATTACHMENTS = DATA / "attachments"
WORKSPACE = DATA / "workspace"
BUILTIN_EXTENSIONS_DIR = ROOT / "extensions"
USER_EXTENSIONS_DIR = DATA / "extensions"
MODELS = PROFILE / "models.json"
DEFAULTS = DATA / "settings.json"
SYSTEM_PROMPT_FILE = PROFILE / "system-prompt.md"
BIN_ROOT = ROOT / "pi-rust" / "bin"
DEFAULT_CWD = Path(os.environ.get("PI_RUST_DEFAULT_CWD") or ROOT).resolve()
THREAD_LIST_LIMIT = 200


def _build_system_binary_dirs() -> tuple[Path, ...]:
    dirs: list[Path] = []
    env_dir = str(os.environ.get("PI_RUST_BIN_DIR") or "").strip()
    if env_dir:
        for part in env_dir.split(os.pathsep):
            if part.strip():
                dirs.append(Path(part.strip()).expanduser())
    elif os.name != "nt":
        dirs.append(Path("/opt/pi-rust/bin"))
    seen: set[str] = set()
    unique: list[Path] = []
    for entry in dirs:
        key = str(entry)
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return tuple(unique)


SYSTEM_BINARY_DIRS: tuple[Path, ...] = _build_system_binary_dirs()


def _build_allowed_roots() -> tuple[Path, ...]:
    """可选限制允许挂载的工作区根目录（PI_RUST_ALLOWED_ROOTS），默认不限制。"""
    raw = str(os.environ.get("PI_RUST_ALLOWED_ROOTS") or "").strip()
    if not raw or raw == "*":
        return ()
    roots: list[Path] = []
    for part in raw.split(os.pathsep):
        text = part.strip()
        if text:
            roots.append(Path(text).expanduser().resolve())
    return tuple(dict.fromkeys(roots))


ALLOWED_ROOTS: tuple[Path, ...] = _build_allowed_roots()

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
    "--no-themes",
    "--no-approve",
    "--extension-runtime",
    "quickjs",
)


def prepare() -> None:
    for path in (PROFILE, SESSIONS, ATTACHMENTS, WORKSPACE, USER_EXTENSIONS_DIR):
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


# ── 工作区沙箱边界校验 ────────────────────────────────────────────────────────


def _is_internal_blocked_path(resolved: Path) -> bool:
    data_resolved = DATA.resolve()
    ws_resolved = WORKSPACE.resolve()
    bin_resolved = BIN_ROOT.resolve()
    if resolved == bin_resolved or resolved.is_relative_to(bin_resolved):
        return True
    if resolved == data_resolved or (
        resolved.is_relative_to(data_resolved)
        and not resolved.is_relative_to(ws_resolved)
    ):
        return True
    return False


def active_service_root() -> Path:
    """动态解析当前服务根目录：优先 settings.json 的 serviceRoot，兜底 default_cwd。"""
    raw = str(read_object(DEFAULTS).get("serviceRoot") or "").strip()
    candidates = ([Path(raw).expanduser()] if raw else []) + [DEFAULT_CWD, ROOT, WORKSPACE]
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_dir() and not _is_internal_blocked_path(resolved):
            return resolved
    return WORKSPACE.resolve()


def validate_service_root(raw: str) -> Path:
    """校验用户指定的新服务根目录：本机任意存在目录均可，但不能指向运行内部目录。"""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("请输入或选择一个服务根目录")
    candidate = Path(text).expanduser()
    if not candidate.exists():
        raise ValueError(f"目录不存在：{candidate}")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("请选择有效的文件夹路径")
    _ensure_allowed_path(resolved, unrestricted=True)
    return resolved


def _ensure_allowed_path(resolved: Path, *, unrestricted: bool = False) -> Path:
    data_resolved = DATA.resolve()
    ws_resolved = WORKSPACE.resolve()
    bin_resolved = BIN_ROOT.resolve()
    if resolved == data_resolved or (
        resolved.is_relative_to(data_resolved)
        and not resolved.is_relative_to(ws_resolved)
    ):
        raise ValueError("不能在运行数据目录中启动或挂载")
    if resolved == bin_resolved or resolved.is_relative_to(bin_resolved):
        raise ValueError("不能在运行器目录中启动或挂载")
    if not unrestricted:
        root = active_service_root()
        if not (resolved.is_relative_to(root) or resolved.is_relative_to(ws_resolved)):
            raise ValueError("目录超出当前服务根目录范围")
    return resolved


def is_path_allowed(path: Path, *, unrestricted: bool = False) -> bool:
    try:
        _ensure_allowed_path(path.resolve(), unrestricted=unrestricted)
        return True
    except (ValueError, OSError):
        return False


def allowed_picker_roots() -> list[dict[str, str]]:
    """返回当前项目选择器的合法起点（锁定在当前服务根目录内）。"""
    root = active_service_root()
    return [{"name": root.name or str(root), "path": str(root)}]


def workspace_path(raw: str, *, unrestricted: bool = False) -> Path:
    """校验一个可挂载的目录：必须存在，且受服务根目录边界约束。"""
    candidate = Path(raw).expanduser() if raw.strip() else active_service_root()
    if not candidate.exists():
        raise ValueError(f"工作目录不存在：{candidate}")
    path = candidate.resolve(strict=True)
    if not path.is_dir():
        raise ValueError("请选择有效的工作目录")
    return _ensure_allowed_path(path, unrestricted=unrestricted)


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


_BLOCKED_EXTRA_ENV = {
    "PATH",
    "HOME",
    "USERPROFILE",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "PI_CODING_AGENT_DIR",
    "PI_CODING_AGENT_SESSION_DIR",
    "PI_EXTENSION_RUNTIME",
    "PI_NODE_PATH",
}


# 构建 pi-rust 子进程环境，仅按白名单透传宿主机变量与已启用扩展的安全配置。
def process_environment(
    directory: Path, extra_env: dict[str, str] | None = None
) -> dict[str, str]:
    """给 pi-rust 子进程的最小环境，Windows 与 POSIX 通用。"""
    environment = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOWLIST}
    if extra_env:
        for key, value in extra_env.items():
            clean_key = str(key or "").strip()
            if not clean_key or clean_key.upper() in _BLOCKED_EXTRA_ENV:
                continue
            if value is None:
                continue
            clean_val = str(value).strip()
            if clean_val and "\0" not in clean_val:
                environment[clean_key] = clean_val
    environment.update(
        PI_CODING_AGENT_DIR=str(PROFILE),
        PI_CODING_AGENT_SESSION_DIR=str(directory),
        PI_TELEMETRY="0",
    )
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        environment.pop(key, None)
    return environment


# ── 进程监护 ──────────────────────────────────────────────────────────────────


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

    # 仅将自定义提示词追加到默认内容，并显式挂载已启用技能目录与 QuickJS 扩展。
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
        *,
        system_prompt_file: Path | None = None,
        skill_dirs: tuple[Path, ...] = (),
        extensions: tuple[Path, ...] = (),
        extra_env: dict[str, str] | None = None,
    ) -> PiConnection:
        args = [
            str(binary),
            *ISOLATED_FLAGS,
            "--mode",
            "rpc",
            "--session-dir",
            str(directory),
        ]
        if system_prompt_file is not None:
            args.extend(["--append-system-prompt", str(system_prompt_file)])
        for skill_dir in skill_dirs:
            if skill_dir.is_dir():
                args.extend(["--skill", str(skill_dir)])
        for ext_path in extensions:
            if ext_path.is_file():
                args.extend(["-e", str(ext_path)])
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
                env=process_environment(directory, extra_env=extra_env),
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


# ── 目录浏览（项目选择器 / 服务根目录选择器） ─────────────────────────────────


def browse_start(directory: str | None = None, *, unrestricted: bool = False) -> str:
    """选择器的起点：unrestricted 允许本机任意目录；否则锁定在当前服务根目录内。"""
    if directory and directory.strip():
        path = Path(directory).expanduser()
    elif unrestricted:
        root = active_service_root()
        path = root if root.is_dir() else Path.home()
    else:
        path = active_service_root()
    if not path.is_dir():
        path = active_service_root() if not unrestricted else Path.home()
    if not path.is_dir():
        if WORKSPACE.is_dir():
            path = WORKSPACE
        else:
            raise ValueError("目录不存在或不可读取")
    resolved = path.resolve(strict=True)
    return str(_ensure_allowed_path(resolved, unrestricted=unrestricted))


def parent_of(directory: str, *, unrestricted: bool = False) -> str | None:
    """上一级；到达系统根或当前服务根目录边界时返回 None。"""
    path = Path(directory).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if not unrestricted:
        root = active_service_root()
        if resolved == root or resolved == WORKSPACE.resolve():
            return None
    parent = resolved.parent
    if parent == resolved:
        return None
    if not is_path_allowed(parent, unrestricted=unrestricted):
        return None
    return str(parent)


def windows_drives(*, unrestricted: bool = False) -> list[dict]:
    """unrestricted 模式返回本机磁盘列表；受限模式仅返回当前服务根目录。"""
    if not unrestricted:
        return allowed_picker_roots()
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


def list_directories(
    directory: str, limit: int = 500, *, unrestricted: bool = False
) -> list[dict]:
    """列出可进入的子目录；跳过系统隐藏目录与运行时/运行器内部目录。"""
    root = _ensure_allowed_path(
        Path(directory).expanduser().resolve(strict=True), unrestricted=unrestricted
    )
    data_resolved = DATA.resolve()
    ws_resolved = WORKSPACE.resolve()
    bin_resolved = BIN_ROOT.resolve()
    entries: list[dict] = []
    with os.scandir(root) as scan:
        for entry in scan:
            if entry.name.startswith("."):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                child = (root / entry.name).resolve()
            except OSError:
                continue
            if child == bin_resolved or child.is_relative_to(bin_resolved):
                continue
            if child == data_resolved or (
                child.is_relative_to(data_resolved)
                and not child.is_relative_to(ws_resolved)
            ):
                continue
            entries.append({"name": entry.name, "path": str(root / entry.name)})
            if len(entries) >= limit:
                break
    entries.sort(key=lambda item: item["name"].lower())
    return entries


def create_directory(parent: str, name: str, *, unrestricted: bool = False) -> str:
    """在当前允许目录下新建一个子目录；只接受单段名字。"""
    parent_resolved = _ensure_allowed_path(
        Path(parent).expanduser().resolve(strict=True), unrestricted=unrestricted
    )
    clean = str(name or "").strip()
    if not clean or clean in {".", ".."} or any(char in clean for char in "/\\\0"):
        raise ValueError("新目录名只能是一段文件夹名")
    target = parent_resolved / clean
    target.mkdir()
    return str(_ensure_allowed_path(target.resolve(), unrestricted=unrestricted))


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
    flags = 0x0040 | 0x0010 | 0x0004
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
