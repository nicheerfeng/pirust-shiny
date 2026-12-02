from __future__ import annotations

import json
import os
import platform
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATA = ROOT / "runtime-data"
PROFILE = DATA / "profiles" / "default"
SESSIONS = DATA / "sessions"
ATTACHMENTS = DATA / "attachments"
WORKSPACE = DATA / "workspace"
MODELS = PROFILE / "models.json"
DEFAULTS = DATA / "settings.json"
MAX_FRAME = 16 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024
MAX_FILE = 20 * 1024 * 1024
MAX_ATTACHMENTS = 6
MAX_PROCESSES = 3
VERSION = "0.12.40"
MODEL_PROTOCOLS = ("openai-completions", "openai-responses", "anthropic-messages")
ISOLATED_FLAGS = (
    "--no-extensions", "--no-mcp", "--no-skills", "--no-prompt-templates",
    "--no-themes", "--no-approve", "--extension-runtime", "quickjs",
)

# ──────────────────────────────────────────────────────────────────────────────
# 平台解析
# ──────────────────────────────────────────────────────────────────────────────

# 上游 yannelli/pi-rust 发布的目标三元组
_TARGETS = {
    ("Windows", "AMD64"): "x86_64-pc-windows-msvc",
    ("Windows", "ARM64"): "aarch64-pc-windows-msvc",
    ("Linux", "x86_64"): "x86_64-unknown-linux-musl",
    ("Linux", "aarch64"): "aarch64-unknown-linux-musl",
    ("Linux", "armv7l"): "armv7-unknown-linux-musleabihf",
    ("Darwin", "x86_64"): "x86_64-apple-darwin",
    ("Darwin", "arm64"): "aarch64-apple-darwin",
}


def platform_target() -> str | None:
    """当前机器对应的 pi-rust 发布目标。"""
    machine = platform.machine()
    system = platform.system()
    return _TARGETS.get((system, machine)) or _TARGETS.get((system, machine.lower()))


BINARY_NAME = "pi.exe" if os.name == "nt" else "pi"
PLATFORM_TARGET = platform_target()
BIN_ROOT = ROOT / "pi-rust" / "bin"

# 目标三元组 → 它能在哪个系统上运行
_TARGET_OS = {
    "pc-windows": "Windows",
    "linux": "Linux",
    "apple-darwin": "Darwin",
}


def target_os(target: str) -> str | None:
    for marker, name in _TARGET_OS.items():
        if marker in target:
            return name
    return None


def discovers_on_host(target: str | None) -> bool:
    """该目标是否就是当前系统能直接运行的平台。"""
    return bool(target) and target_os(target) == platform.system()


def discover_runners() -> list[dict]:
    """扫描 pi-rust/bin，返回可选运行器列表（按目标三元组排序）。"""
    found: list[dict] = []
    if not BIN_ROOT.is_dir():
        return found
    for entry in sorted(BIN_ROOT.iterdir()):
        if entry.is_dir():
            binary = entry / ("pi.exe" if os.name == "nt" else "pi")
            if not binary.is_file():
                binary = entry / "pi.exe"
            if not binary.is_file():
                binary = entry / "pi"
            if binary.is_file():
                found.append({
                    "id": entry.name,
                    "target": entry.name,
                    "label": entry.name,
                    "path": binary,
                    "matches_host": discovers_on_host(entry.name),
                })
        elif entry.is_file() and entry.name in {"pi", "pi.exe"}:
            target = PLATFORM_TARGET or "flat"
            found.append({
                "id": target,
                "target": target,
                "label": f"{target}（bin 根目录）",
                "path": entry,
                "matches_host": True,
            })
    return found


def runner_choice() -> str:
    """用户显式选择的运行器 id；空表示按当前平台自动。"""
    try:
        value = read_object(DEFAULTS).get("runner")
    except (OSError, ValueError):
        return ""
    return value if isinstance(value, str) else ""


def save_runner_choice(value: str) -> None:
    """保存运行器选择（空字符串 = 按当前平台自动），并刷新进程内解析结果。"""
    data = read_object(DEFAULTS)
    if value:
        data["runner"] = value
    else:
        data.pop("runner", None)
    save_object(DEFAULTS, data)
    global BINARY
    BINARY = resolve_binary()


def binary_candidates() -> list[Path]:
    """按优先级列出可能的可执行文件：显式选择 → 平台子目录 → 扁平放置。"""
    paths: list[Path] = []
    chosen = runner_choice()
    if chosen:
        selected = next((r for r in discover_runners() if r["id"] == chosen), None)
        if selected:
            paths.append(selected["path"])
    if PLATFORM_TARGET:
        paths.append(BIN_ROOT / PLATFORM_TARGET / BINARY_NAME)
    paths.append(BIN_ROOT / BINARY_NAME)
    return paths


def resolve_binary() -> Path:
    """返回实际存在的运行器路径；都不存在时返回首选路径，便于提示缺失。"""
    for path in binary_candidates():
        if path.is_file():
            return path
    return binary_candidates()[0]


def binary_available() -> bool:
    return BINARY.is_file()


def binary_problem() -> str | None:
    """给出缺失、不可执行或平台不匹配的具体原因，正常时返回 None。"""
    chosen = runner_choice()
    path = BINARY
    if chosen and not path.is_file():
        return f"选择的运行器不存在：{path}"
    if chosen:
        target = next((r["target"] for r in discover_runners() if r["id"] == chosen), chosen)
        if not discovers_on_host(target):
            return (f"已选择 {target} 运行器，但它不能在 {platform.system()} 上运行；"
                    f"请切换到本机平台或在对应系统上使用")
    if PLATFORM_TARGET is None and not chosen:
        return f"当前平台（{platform.system()} {platform.machine()}）没有对应的 pi-rust 发行包"
    if not path.is_file():
        return f"缺少运行器：{path}（可从 pi-rust {VERSION} 发行包解压后放到该位置）"
    if os.name != "nt" and not os.access(path, os.X_OK):
        return f"运行器没有执行权限：{path}（chmod +x 后重试）"
    return None


def prepare() -> None:
    for path in (PROFILE, SESSIONS, ATTACHMENTS, WORKSPACE):
        path.mkdir(parents=True, exist_ok=True)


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
    path = (Path(raw).expanduser() if raw.strip() else WORKSPACE).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("请选择有效的工作目录")
    if path == DATA or DATA in path.parents and path != WORKSPACE and WORKSPACE not in path.parents:
        raise ValueError("不能在运行数据目录中启动会话")
    return path


_ENV_ALLOWLIST = {
    "PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA", "APPDATA", "USERPROFILE",
    "PROGRAMDATA", "TEMP", "TMP", "TMPDIR",
    "HOME", "LANG", "LC_ALL", "TERM", "SHELL", "USER", "LOGNAME",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
}


def process_environment(directory: Path) -> dict[str, str]:
    """给 pi-rust 子进程的最小环境，Windows 与 POSIX 通用。"""
    environment = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOWLIST}
    environment.update(
        PI_CODING_AGENT_DIR=str(PROFILE),
        PI_CODING_AGENT_SESSION_DIR=str(directory),
        PI_TELEMETRY="0",
    )
    # 子进程不需要 Python 相关注入
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        environment.pop(key, None)
    return environment


def describe_platform() -> str:
    return f"{platform.system()} {platform.machine()} → {PLATFORM_TARGET or '不支持'}"


# 放在文件末尾：resolve_binary 依赖上面定义的 read_object
BINARY = resolve_binary()
