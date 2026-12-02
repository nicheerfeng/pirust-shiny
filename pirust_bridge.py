"""pi-rust 子进程监护：Windows 用 Job Object，POSIX 用进程组信号。

两条实现共享同一组接口，PiConnection 只依赖 ProcessGuard 协议：
    spawn_kwargs() -> dict     传给 subprocess.Popen
    attach(process)            启动后接管（Windows 加入 Job）
    kill(process)              强制结束整棵进程树
    close()                    释放监护资源
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
from pathlib import Path
from typing import Protocol

import pirust_config as config
from pirust_config import ISOLATED_FLAGS, MAX_FRAME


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
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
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
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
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
        # 让子进程成为新会话的首进程，从而独占一个进程组
        return {"start_new_session": True}

    def attach(self, process: subprocess.Popen) -> None:
        # 无需额外接管：start_new_session 已经建立进程组
        return None

    @staticmethod
    def _signal_group(process: subprocess.Popen, sig: int) -> bool:
        try:
            os.killpg(os.getpgid(process.pid), sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False

    def kill(self, process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        if not self._signal_group(process, signal.SIGTERM):
            return
        try:
            process.wait(timeout=1.5)
            return
        except subprocess.TimeoutExpired:
            pass
        self._signal_group(process, getattr(signal, "SIGKILL", signal.SIGTERM))

    def close(self) -> None:
        return None


def create_guard() -> ProcessGuard:
    return WindowsJobGuard() if os.name == "nt" else PosixGroupGuard()


class PiConnection:
    def __init__(self, process: subprocess.Popen, guard: ProcessGuard, receive, disconnected) -> None:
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
        path: Path | None,
        receive,
        disconnected,
    ) -> PiConnection:
        problem = config.binary_problem()
        if problem:
            raise RuntimeError(problem)
        args = [str(config.BINARY), *ISOLATED_FLAGS, "--mode", "rpc", "--session-dir", str(directory)]
        args.extend(["--session", str(path)] if path else ["--session-id", identity])
        guard = create_guard()
        process = None
        try:
            process = subprocess.Popen(
                args,
                cwd=cwd,
                env=config.process_environment(directory),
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
        packet = (json.dumps({"type": kind, "id": key, **fields}, ensure_ascii=False) + "\n").encode()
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
        stream.write(data)
        stream.flush()

    async def read(self) -> None:
        reason = "Pi Rust 进程已退出"
        try:
            while raw := await asyncio.to_thread(self.process.stdout.readline, MAX_FRAME + 1):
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
        if value.get("success") is True:
            data = value.get("data")
            future.set_result(data if isinstance(data, dict) else {})
        else:
            future.set_exception(RuntimeError(str(value.get("error") or "Pi Rust 拒绝了请求")[:2000]))

    async def drain_errors(self) -> None:
        try:
            while await asyncio.to_thread(self.process.stderr.read1, 8192):
                pass
        except OSError:
            pass

    async def close(self) -> None:
        if self.closing_task is None:
            self.closed = True
            self.closing_task = asyncio.create_task(self._close_process())
        await asyncio.shield(self.closing_task)

    async def _close_process(self) -> None:
        closing = asyncio.create_task(asyncio.to_thread(self.process.stdin.close))
        try:
            await asyncio.to_thread(self.process.wait, 3)
        except subprocess.TimeoutExpired:
            self.guard.kill(self.process)
            if self.process.poll() is None:
                self.process.kill()
            await asyncio.to_thread(self.process.wait)
        finally:
            self.guard.close()
        await asyncio.gather(closing, self.reader, self.errors, return_exceptions=True)
        self.process.stdout.close()
        self.process.stderr.close()
