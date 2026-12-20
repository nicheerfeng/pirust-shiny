"""配置层：平台与运行器、模型服务商、项目、偏好、密钥。

全部是“用户可改、程序只读”的事实，没有会话状态，也没有界面。
数据源只有两个文件：data/pi_rust_agent/settings.json 与 profiles/default/models.json。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from .kernel import (
    BIN_ROOT,
    BUILTIN_EXTENSIONS_DIR,
    DEFAULT_CWD,
    DEFAULTS,
    MODEL_PROTOCOLS,
    MODELS,
    SYSTEM_BINARY_DIRS,
    SYSTEM_PROMPT_FILE,
    USER_EXTENSIONS_DIR,
    VERSION,
    WORKSPACE,
    active_service_root,
    read_object,
    save_object,
    validate_service_root,
    workspace_path,
)

# ── 读取缓存 ──────────────────────────────────────────────────────────────────

_documents: dict[Path, tuple[int, dict]] = {}
_runners: tuple[tuple[int, ...], list[dict]] | None = None
_binary: tuple[tuple[str, tuple[int, ...]], Path] | None = None


def _stamp(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _binary_dir_stamps() -> tuple[int, ...]:
    return tuple(_stamp(directory) for directory in (BIN_ROOT, *SYSTEM_BINARY_DIRS))


def _document(path: Path) -> dict:
    stamp = _stamp(path)
    cached = _documents.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    value = read_object(path)
    _documents[path] = (stamp, value)
    return value


THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")

# ── 平台与运行器 ──────────────────────────────────────────────────────────────

_TARGETS = {
    ("Windows", "AMD64"): "x86_64-pc-windows-msvc",
    ("Windows", "ARM64"): "aarch64-pc-windows-msvc",
    ("Linux", "x86_64"): "x86_64-unknown-linux-musl",
    ("Linux", "aarch64"): "aarch64-unknown-linux-musl",
    ("Linux", "armv7l"): "armv7-unknown-linux-musleabihf",
    ("Darwin", "x86_64"): "x86_64-apple-darwin",
    ("Darwin", "arm64"): "aarch64-apple-darwin",
}

_TARGET_OS = {
    "pc-windows": "Windows",
    "linux": "Linux",
    "apple-darwin": "Darwin",
}


def platform_target() -> str | None:
    """当前机器对应的 pi-rust 发布目标。"""
    machine = platform.machine()
    system = platform.system()
    return _TARGETS.get((system, machine)) or _TARGETS.get((system, machine.lower()))


BINARY_NAME = "pi.exe" if os.name == "nt" else "pi"
PLATFORM_TARGET = platform_target()


def target_os(target: str) -> str | None:
    for marker, name in _TARGET_OS.items():
        if marker in target:
            return name
    return None


def discovers_on_host(target: str | None) -> bool:
    """该目标是否就是当前系统能直接运行的平台。"""
    return bool(target) and target_os(target) == platform.system()


def _scan_runner_dir(root: Path, *, is_system: bool, seen_paths: set[str], seen_ids: set[str], found: list[dict]) -> None:
    if not root.is_dir():
        return
    for entry in sorted(root.iterdir()):
        if entry.is_dir():
            binary = entry / ("pi.exe" if os.name == "nt" else "pi")
            if not binary.is_file():
                binary = entry / "pi.exe"
            if not binary.is_file():
                binary = entry / "pi"
            if binary.is_file():
                key = str(binary.resolve()).casefold()
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                runner_id = entry.name if entry.name not in seen_ids else f"{entry.name}@{root}"
                seen_ids.add(runner_id)
                label = f"{entry.name}（系统目录）" if is_system else entry.name
                found.append(
                    {
                        "id": runner_id,
                        "target": entry.name,
                        "label": label,
                        "path": binary,
                        "matches_host": discovers_on_host(entry.name),
                    }
                )
        elif entry.is_file() and entry.name in {"pi", "pi.exe"}:
            key = str(entry.resolve()).casefold()
            if key in seen_paths:
                continue
            seen_paths.add(key)
            target = PLATFORM_TARGET or "flat"
            runner_id = f"sys:{target}" if is_system or target in seen_ids else target
            seen_ids.add(runner_id)
            suffix = "系统目录" if is_system else "bin 根目录"
            found.append(
                {
                    "id": runner_id,
                    "target": target,
                    "label": f"{target}（{suffix}）",
                    "path": entry,
                    "matches_host": entry.name == BINARY_NAME,
                }
            )


def discover_runners() -> list[dict]:
    """扫描 pi-rust/bin 与系统预装目录，返回可选运行器列表（按优先级与目标排序）。"""
    global _runners
    stamps = _binary_dir_stamps()
    if _runners is not None and _runners[0] == stamps:
        return [dict(item) for item in _runners[1]]
    found: list[dict] = []
    seen_paths: set[str] = set()
    seen_ids: set[str] = set()
    _scan_runner_dir(
        BIN_ROOT, is_system=False, seen_paths=seen_paths, seen_ids=seen_ids, found=found
    )
    for sys_dir in SYSTEM_BINARY_DIRS:
        if sys_dir.resolve() != BIN_ROOT.resolve():
            _scan_runner_dir(
                sys_dir, is_system=True, seen_paths=seen_paths, seen_ids=seen_ids, found=found
            )
    _runners = (stamps, found)
    return [dict(item) for item in found]


def runner_choice() -> str:
    """用户显式选择的运行器 id；空表示按当前平台自动。"""
    try:
        value = _document(DEFAULTS).get("runner")
    except (OSError, ValueError):
        return ""
    return value if isinstance(value, str) else ""


def binary_candidates() -> list[Path]:
    """按优先级列出可能的可执行文件：显式选择 → 内置平台目录 → 内置扁平 → 系统预装目录。

    注意：绝不搜索全局 PATH，避免误命中 /opt/pi-agent/bin/pi（Node 版 pi）。
    """
    paths: list[Path] = []
    chosen = runner_choice()
    if chosen:
        selected = next((r for r in discover_runners() if r["id"] == chosen), None)
        if selected:
            paths.append(selected["path"])
    if PLATFORM_TARGET:
        paths.append(BIN_ROOT / PLATFORM_TARGET / BINARY_NAME)
    paths.append(BIN_ROOT / BINARY_NAME)
    for sys_dir in SYSTEM_BINARY_DIRS:
        if PLATFORM_TARGET:
            paths.append(sys_dir / PLATFORM_TARGET / BINARY_NAME)
        paths.append(sys_dir / BINARY_NAME)
    return paths


def _is_executable(path: Path) -> bool:
    try:
        return os.access(path, os.X_OK)
    except OSError:
        return False


def _ensure_executable(path: Path) -> bool:
    """POSIX 下尝试自动为存在的二进制补全可执行权限。"""
    if os.name == "nt":
        return True
    if _is_executable(path):
        return True
    try:
        mode = path.stat().st_mode
        os.chmod(path, mode | 0o111)
    except OSError:
        return _is_executable(path)
    return _is_executable(path)


def resolve_binary() -> Path:
    """返回实际存在的运行器路径；都不存在时返回首选路径，便于提示缺失。"""
    global _binary
    chosen = runner_choice()
    stamps = _binary_dir_stamps()
    if _binary is not None and _binary[0] == (chosen, stamps):
        return _binary[1]
    candidates = binary_candidates()
    found = next((path for path in candidates if path.is_file()), candidates[0])
    if found.is_file():
        _ensure_executable(found)
    _binary = ((chosen, stamps), found)
    return found


def binary_available() -> bool:
    return resolve_binary().is_file()


def binary_problem() -> str | None:
    """给出缺失、不可执行或平台不匹配的具体原因，正常时返回 None。"""
    chosen = runner_choice()
    path = resolve_binary()
    runners = discover_runners()
    if chosen and not path.is_file():
        return f"选择的运行器不存在：{path}"
    if chosen:
        target = next((r["target"] for r in runners if r["id"] == chosen), chosen)
        if not discovers_on_host(target):
            return (
                f"已选择 {target} 运行器，但它不能在 {platform.system()} 上运行；"
                f"请切换到本机平台或在对应系统上使用"
            )
    if PLATFORM_TARGET is None and not chosen:
        return f"当前平台（{platform.system()} {platform.machine()}）没有对应的 pi-rust 发行包"
    if not path.is_file():
        return f"缺少运行器：{path}（可从 pi-rust {VERSION} 发行包解压后放到该位置）"
    if os.name != "nt" and not _ensure_executable(path):
        return f"运行器没有执行权限：{path}（chmod +x 后重试）"
    return None


def describe_platform() -> str:
    return f"{platform.system()} {platform.machine()} → {PLATFORM_TARGET or '不支持'}"


# ── 模型服务商 ────────────────────────────────────────────────────────────────

MAX_PROVIDER_MODELS = 200
PROVIDER_EXTRA_FIELDS = ("compat", "headers", "authHeader")
MODEL_FIELDS = {
    "id",
    "name",
    "input",
    "reasoning",
    "contextWindow",
    "maxTokens",
    "cost",
    "compat",
    "thinkingLevelMap",
}


# 校验公共连接配置和组装完成的模型列表，保持运行器的存储格式。
def normalize_provider(value: dict, key: str = "") -> dict:
    api = value.get("api")
    if api not in MODEL_PROTOCOLS:
        raise ValueError("不支持该模型协议")
    address = str(value.get("baseUrl", "")).strip()
    parsed = urlsplit(address)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("请输入不含凭据、查询参数或片段的服务地址")
    raw_models = value.get("models")
    if not isinstance(raw_models, list) or not 1 <= len(raw_models) <= MAX_PROVIDER_MODELS:
        raise ValueError(f"每个服务商应配置 1 至 {MAX_PROVIDER_MODELS} 个模型")
    models = []
    for item in raw_models:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or not item["id"].strip()
        ):
            raise ValueError("模型必须包含标识")
        models.append(
            {
                name: deepcopy(field)
                for name, field in item.items()
                if name in MODEL_FIELDS
            }
        )
    if len({item["id"] for item in models}) != len(models):
        raise ValueError("同个服务商的模型标识不可重复")
    config = {"api": api, "baseUrl": address, "models": models}
    for extra in PROVIDER_EXTRA_FIELDS:
        if extra in value and value[extra] is not None:
            config[extra] = deepcopy(value[extra])
    if key:
        if key.startswith("!") or any(char in key for char in "\r\n\0"):
            raise ValueError("密钥不得包含凭据命令或控制字符")
        config["apiKey"] = key
    return config


def providers() -> dict:
    result = _document(MODELS).get("providers", {})
    if not isinstance(result, dict):
        raise ValueError("模型配置中的服务商必须是对象")
    return result


def _as_int(value: object) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def public_catalog() -> list[dict]:
    return [
        {
            "provider": provider,
            "id": model["id"],
            "name": model.get("name") or model["id"],
            "vision": "image" in (model.get("input") or []),
            "reasoning": bool(model.get("reasoning")),
            "contextWindow": _as_int(model.get("contextWindow")),
        }
        for provider, config in providers().items()
        for model in config.get("models", [])
    ]


def catalog_options() -> dict[str, str]:
    """下拉用的「服务商/模型 → 显示名」。"""
    return {
        f"{i['provider']}/{i['id']}": f"{i['name']} · {i['provider']}"
        for i in public_catalog()
    }


def _is_valid_provider_char(char: str) -> bool:
    if char.isascii():
        return char.isalnum() or char in "-_."
    return "\u4e00" <= char <= "\u9fff" or "\u3400" <= char <= "\u4dbf"


# 保存单个服务商，未提供新密钥时沿用原密钥。
def save_provider(name: str, value: dict, new_key: str) -> None:
    if (
        not name
        or len(name) > 100
        or not all(_is_valid_provider_char(char) for char in name)
    ):
        raise ValueError("服务商标识仅支持中文、英文字母、数字、点、下划线和短横线")
    target = dict(providers())
    target[name] = normalize_provider(
        value, new_key or target.get(name, {}).get("apiKey", "")
    )
    save_object(MODELS, {"providers": target})


def delete_provider(name: str) -> None:
    """从配置中移除一个服务商（不动会话与存档）。"""
    target = providers()
    if name not in target:
        raise ValueError("服务商不存在")
    target.pop(name)
    save_object(MODELS, {"providers": target})


def import_local_models(source: Path, *, include_keys: bool = False) -> tuple[int, int]:
    """从另一份 models.json 导入服务商；同名跳过。"""
    target = providers()
    imported = skipped = 0
    for name, value in read_object(source).get("providers", {}).items():
        if name in target or not isinstance(value, dict):
            skipped += 1
            continue
        key = value.get("apiKey", "") if include_keys else ""
        try:
            target[name] = normalize_provider(
                value, key if isinstance(key, str) and not key.startswith("!") else ""
            )
        except ValueError:
            skipped += 1
        else:
            imported += 1
    if imported:
        save_object(MODELS, {"providers": target})
    return imported, skipped


def secret_values() -> tuple[str, ...]:
    try:
        return tuple(
            key
            for cfg in providers().values()
            if isinstance(cfg, dict)
            and isinstance(key := cfg.get("apiKey"), str)
            and len(key) >= 8
        )
    except (OSError, ValueError):
        return ()


def scrub(text: str, secrets: tuple[str, ...] | None = None) -> str:
    for key in secret_values() if secrets is None else secrets:
        text = text.replace(key, "[凭据已隐藏]")
    return text


# ── 偏好：默认目录与最近使用 ─────────────────────────────────────────────────


def defaults() -> dict:
    """保留 cwd 读取；model/thinking 不再作为用户可配置项。"""
    result = _document(DEFAULTS)
    return {"cwd": str(result.get("cwd") or "")}


def save_cwd(cwd: str) -> None:
    data = _document(DEFAULTS)
    data["cwd"] = str(workspace_path(cwd))
    save_object(DEFAULTS, data)


def recent() -> dict:
    """最近一次实际使用的模型、思考等级与活跃线程（跨端同步沿用）。"""
    value = _document(DEFAULTS).get("recent")
    if not isinstance(value, dict):
        return {"model": "", "thinking": "", "thread_id": ""}
    return {
        "model": str(value.get("model") or ""),
        "thinking": str(value.get("thinking") or ""),
        "thread_id": str(value.get("thread_id") or ""),
    }


def remember(model: str, thinking: str) -> None:
    """记下最近使用的模型与思考等级；空值不覆盖已有记录，且保留 thread_id。"""
    current = recent()
    model = str(model or "").strip()
    thinking = str(thinking or "").strip()
    if not model and not thinking:
        return
    if model == current["model"] and thinking == current["thinking"]:
        return
    data = _document(DEFAULTS)
    data["recent"] = {
        "model": model or current["model"],
        "thinking": thinking or current["thinking"],
        "thread_id": current["thread_id"],
    }
    save_object(DEFAULTS, data)


# 读取最近一次阅读或编辑的真实线程 ID（跨端同步）。
def recent_thread() -> str:
    return recent()["thread_id"]


# 持久化最近一次阅读或编辑的真实线程 ID；忽略草稿与空值，同值跳过写盘。
def remember_thread(thread_id: str) -> None:
    tid = str(thread_id or "").strip()
    if not tid or tid.startswith("draft:"):
        return
    current = recent()
    if tid == current["thread_id"]:
        return
    data = _document(DEFAULTS)
    data["recent"] = {
        "model": current["model"],
        "thinking": current["thinking"],
        "thread_id": tid,
    }
    save_object(DEFAULTS, data)


def first_model() -> str:
    """配置里的第一个模型，用作兜底。"""
    for item in public_catalog():
        return f"{item['provider']}/{item['id']}"
    return ""


def resolve_model(candidate: str) -> str:
    """按「给定值 → 最近使用 → 第一个」的顺序挑一个可用模型。"""
    available = {f"{item['provider']}/{item['id']}" for item in public_catalog()}
    if candidate and candidate in available:
        return candidate
    latest = recent()["model"]
    if latest and latest in available:
        return latest
    return first_model()


def resolve_thinking(candidate: str, levels: list[str]) -> str:
    """思考等级同理：给定值 → 最近使用 → 第一个可用。"""
    if candidate and candidate in levels:
        return candidate
    latest = recent()["thinking"]
    if latest and latest in levels:
        return latest
    return levels[0] if levels else ""


# ── 项目列表 ──────────────────────────────────────────────────────────────────


def projects() -> list[dict]:
    """已挂载的项目列表；旧版只有单个 cwd 时自动迁移成第一条项目。"""
    data = _document(DEFAULTS)
    raw = data.get("projects")
    items: list[dict] = []
    if isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            path = str(entry.get("path") or "").strip()
            if not path:
                continue
            items.append(
                {
                    "path": path,
                    "name": str(entry.get("name") or Path(path).name or path),
                }
            )
    if not items and not isinstance(raw, list):
        legacy = str(data.get("cwd") or "").strip()
        if legacy:
            items = [{"path": legacy, "name": Path(legacy).name or legacy}]
    return items


def ensure_default_project(default_dir: Path | None = None) -> None:
    """首次初始化时若尚未建立 projects 配置，则自动挂载默认项目目录（如 trade_agentic）。"""
    data = _document(DEFAULTS)
    if "projects" in data or str(data.get("cwd") or "").strip():
        return
    target = default_dir or DEFAULT_CWD
    try:
        resolved = workspace_path(str(target))
    except (ValueError, OSError):
        try:
            resolved = workspace_path(str(WORKSPACE))
        except (ValueError, OSError):
            return
    try:
        add_project(str(resolved), resolved.name or str(resolved))
    except (ValueError, OSError):
        pass


# 写盘前复制配置，失败时不污染当前可见的项目顺序。
def _save_projects(items: list[dict]) -> None:
    data = dict(_document(DEFAULTS))
    data["projects"] = items
    data.pop("cwd", None)
    save_object(DEFAULTS, data)


def add_project(raw_path: str, name: str = "") -> dict:
    """挂载一个目录：路径必须存在且受工作区沙箱允许，按绝对路径去重。"""
    path = workspace_path(raw_path)
    items = projects()
    key = str(path).casefold()
    for item in items:
        try:
            existing_key = str(Path(item["path"]).resolve()).casefold()
        except OSError:
            existing_key = str(item["path"]).casefold()
        if existing_key == key:
            raise ValueError("该项目已在列表中")
    entry = {
        "path": str(path),
        "name": " ".join((name or path.name or str(path)).split())[:80],
    }
    items.append(entry)
    _save_projects(items)
    return entry


def remove_project(raw_path: str) -> None:
    """只取消界面挂载，磁盘目录与会话数据一概不动。"""
    items = projects()
    key = str(Path(raw_path)).casefold()
    remaining = [i for i in items if str(Path(i["path"])).casefold() != key]
    if len(remaining) == len(items):
        raise ValueError("项目不存在")
    _save_projects(remaining)


# 校验完整的挂载列表后仅保存顺序，不挪动文件或会话。
def reorder_projects(paths: tuple[str, ...] | list[str]) -> None:
    items = projects()
    by_path = {item["path"]: item for item in items}
    requested = set(paths)
    if len(paths) != len(items) or len(requested) != len(paths) or requested != by_path.keys():
        raise ValueError("项目列表已变化，请重新排序")
    if list(paths) != list(by_path):
        _save_projects([by_path[path] for path in paths])


def _git_directory(path: Path) -> Path | None:
    marker = path / ".git"
    if marker.is_dir():
        return marker.resolve()
    if not marker.is_file():
        return None
    with marker.open(encoding="utf-8", errors="replace") as stream:
        locator = stream.readline(4096).strip()
    if not locator.startswith("gitdir: "):
        return None
    git_directory = (path / locator.removeprefix("gitdir: ")).resolve()
    common = git_directory / "commondir"
    if common.is_file():
        with common.open(encoding="utf-8", errors="replace") as stream:
            return (git_directory / stream.readline(4096).strip()).resolve()
    return git_directory


# 只给相邻的同仓库项目加分组标题，不改变已保存的列表顺序。
def project_groups(items: list[dict]) -> list[tuple[str, list[dict]]]:
    groups: list[tuple[tuple[str, str], list[dict]]] = []
    for item in items:
        path = Path(item["path"])
        repository = None
        try:
            for parent in (path, *path.parents):
                repository = _git_directory(parent)
                if repository is not None:
                    break
        except (OSError, RuntimeError):
            repository = None
        key = ("repository", str(repository)) if repository else ("path", str(path))
        if groups and groups[-1][0] == key:
            groups[-1][1].append(item)
        else:
            groups.append((key, [item]))
    return [
        (
            Path(value).parent.name if kind == "repository" and len(group) > 1 else "",
            group,
        )
        for (kind, value), group in groups
    ]


def appearance() -> dict[str, str]:
    settings = _document(DEFAULTS).get("appearance")
    saved = settings if isinstance(settings, dict) else {}
    return {
        "density": "compact" if saved.get("density") == "compact" else "normal",
        "font": "large" if saved.get("font") == "large" else "normal",
        "language": "en" if saved.get("language") == "en" else "zh-Hans",
    }


def is_in_service_root(raw_path: str, root: Path | None = None) -> bool:
    """判断路径是否位于当前服务根目录内。"""
    base = (root or active_service_root()).resolve()
    try:
        candidate = Path(raw_path).expanduser().resolve()
    except OSError:
        return False
    return candidate.is_relative_to(base)


def split_projects_by_service_root(items: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """把已挂载项目拆分为：服务根目录内可见项目、根目录外隐藏项目。"""
    root = active_service_root()
    source = projects() if items is None else items
    visible: list[dict] = []
    hidden: list[dict] = []
    for entry in source:
        if is_in_service_root(str(entry.get("path") or ""), root):
            visible.append(entry)
        else:
            hidden.append(entry)
    return visible, hidden


def service_root() -> str:
    """返回当前生效的服务根目录路径字符串。"""
    return str(active_service_root())


def save_service_root(raw_path: str) -> Path:
    """校验并持久化服务根目录到 settings.json。"""
    resolved = validate_service_root(raw_path)
    settings = dict(_document(DEFAULTS))
    settings["serviceRoot"] = str(resolved)
    save_object(DEFAULTS, settings)
    return resolved


# 一次保存运行器、服务根目录和外观，保留其他设置。
def save_general_settings(
    runner: str,
    density: str,
    font: str,
    language: str,
    service_root_path: str | None = None,
) -> None:
    if (
        density not in {"normal", "compact"}
        or font not in {"normal", "large"}
        or language not in {"zh-Hans", "en"}
    ):
        raise ValueError("无效的外观设置")
    settings = dict(_document(DEFAULTS))
    if service_root_path is not None and service_root_path.strip():
        settings["serviceRoot"] = str(validate_service_root(service_root_path))
    if runner:
        settings["runner"] = runner
    else:
        settings.pop("runner", None)
    settings["appearance"] = {"density": density, "font": font, "language": language}
    save_object(DEFAULTS, settings)
    global BINARY
    BINARY = resolve_binary()


MAX_SYSTEM_PROMPT_CHARS = 100_000


# 旧版的模式不再参与生效判断，原有提示词正文继续保留。
def system_prompt() -> str:
    raw = _document(DEFAULTS).get("systemPrompt")
    content = raw.get("content") if isinstance(raw, dict) else None
    return content if isinstance(content, str) else ""


# 非空正文生成供运行器追加的文件；清空后仅使用默认提示词。
def sync_system_prompt_file(content: str) -> Path | None:
    if not content.strip():
        SYSTEM_PROMPT_FILE.unlink(missing_ok=True)
        return None
    SYSTEM_PROMPT_FILE.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n")
    try:
        existing = SYSTEM_PROMPT_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = None
    if existing != normalized:
        SYSTEM_PROMPT_FILE.write_text(normalized, encoding="utf-8", newline="\n")
    return SYSTEM_PROMPT_FILE


# 只保存提示词正文，空白内容表示清除自定义提示词。
def save_system_prompt(content: str) -> None:
    text = content.replace("\r\n", "\n")
    if "\0" in text:
        raise ValueError("系统提示词不能包含空字符")
    if len(text) > MAX_SYSTEM_PROMPT_CHARS:
        raise ValueError(f"系统提示词不能超过 {MAX_SYSTEM_PROMPT_CHARS} 个字符")
    settings = dict(_document(DEFAULTS))
    settings["systemPrompt"] = {"content": text}
    sync_system_prompt_file(text)
    save_object(DEFAULTS, settings)


# ── 扩展插件配置与自动发现 ────────────────────────────────────────────────────

_EXT_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_EXT_ALLOWED_SUFFIXES = {".ts", ".js", ".mjs"}
_EXT_BLOCKED_ENV_KEYS = {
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

BUILTIN_EXTENSIONS: tuple[dict, ...] = (
    {
        "id": "web-search",
        "title": "Web Search（联网搜索）",
        "description": "支持 AnySearch 主力搜索与正文提取、百度网页/学术搜索，以及无 Key 的 Bing RSS 兜底搜索。",
        "file": "web-search.ts",
        "default_enabled": True,
        "tools": (
            "web_search",
            "web_fetch",
            "baidu_academic_search",
            "batch_search",
            "multi_search",
            "list_search_domains",
        ),
        "fields": (
            {
                "key": "ANYSEARCH_API_KEY",
                "label": "AnySearch API Key",
                "secret": True,
                "placeholder": "留空时 web_search 自动降级为 Bing RSS 兜底搜索",
                "hint": "配置后优先使用 AnySearch 通用/垂直检索与正文提取。",
            },
            {
                "key": "BAIDU_API_KEY",
                "label": "百度千帆 API Key",
                "secret": True,
                "placeholder": "用于 baidu_academic_search（百度网页与学术检索）",
                "hint": "填写百度千帆 AppBuilder Bearer Key。",
            },
        ),
    },
)


def _saved_extensions_map() -> dict[str, dict]:
    raw = _document(DEFAULTS).get("extensions")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for ext_id, entry in raw.items():
        if isinstance(ext_id, str) and isinstance(entry, dict):
            out[ext_id] = entry
    return out


def _normalize_ext_env(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            raise ValueError("环境变量名必须是字符串")
        key = k.strip()
        if not key:
            continue
        if not _EXT_ENV_KEY_RE.match(key):
            raise ValueError(f"非法环境变量名：{key}")
        if key.upper() in _EXT_BLOCKED_ENV_KEYS:
            raise ValueError(f"不允许覆盖受保护系统环境变量：{key}")
        if v is None:
            continue
        if isinstance(v, (dict, list)):
            raise ValueError(f"环境变量 {key} 的值必须是字符串")
        val = str(v).strip()
        if "\0" in val or "\n" in val or "\r" in val:
            raise ValueError(f"环境变量 {key} 不能包含换行或空字符")
        if val:
            cleaned[key] = val
    return cleaned


# 汇总内置扩展与用户扩展目录中的全部插件，并合并 settings.json 的启用状态与环境变量。
def extensions_catalog() -> list[dict]:
    saved = _saved_extensions_map()
    items: list[dict] = []
    seen_ids: set[str] = set()

    for spec in BUILTIN_EXTENSIONS:
        ext_id = str(spec["id"])
        seen_ids.add(ext_id)
        path = (BUILTIN_EXTENSIONS_DIR / spec["file"]).resolve()
        stored = saved.get(ext_id, {})
        enabled = (
            bool(stored["enabled"])
            if "enabled" in stored
            else bool(spec.get("default_enabled", False))
        )
        raw_env = stored.get("env") if isinstance(stored.get("env"), dict) else {}
        env_map = {
            str(k).strip(): str(v).strip()
            for k, v in raw_env.items()
            if isinstance(k, str) and k.strip() and v is not None and str(v).strip()
        }
        items.append(
            {
                "id": ext_id,
                "title": spec["title"],
                "description": spec["description"],
                "source": "builtin",
                "path": str(path),
                "exists": path.is_file(),
                "enabled": enabled and path.is_file(),
                "tools": list(spec.get("tools", ())),
                "fields": [dict(f) for f in spec.get("fields", ())],
                "env": env_map,
            }
        )

    if USER_EXTENSIONS_DIR.is_dir():
        for entry in sorted(USER_EXTENSIONS_DIR.iterdir(), key=lambda p: p.name.casefold()):
            if not entry.is_file():
                continue
            if entry.name.startswith((".", "_")):
                continue
            if entry.suffix.lower() not in _EXT_ALLOWED_SUFFIXES:
                continue
            ext_id = f"custom:{entry.stem}"
            if ext_id in seen_ids:
                ext_id = f"custom:{entry.name}"
            if ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)
            stored = saved.get(ext_id, {})
            enabled = bool(stored.get("enabled", False))
            raw_env = stored.get("env") if isinstance(stored.get("env"), dict) else {}
            env_map = {
                str(k).strip(): str(v).strip()
                for k, v in raw_env.items()
                if isinstance(k, str) and k.strip() and v is not None and str(v).strip()
            }
            items.append(
                {
                    "id": ext_id,
                    "title": entry.name,
                    "description": f"自定义扩展文件（{entry.name}）",
                    "source": "custom",
                    "path": str(entry.resolve()),
                    "exists": True,
                    "enabled": enabled,
                    "tools": [],
                    "fields": [],
                    "env": env_map,
                }
            )
    return items


# 返回当前全部已启用扩展的文件路径、合并环境变量及配置指纹（用于会话按需热重建）。
def active_extensions_runtime() -> tuple[tuple[Path, ...], dict[str, str], str]:
    paths: list[Path] = []
    merged_env: dict[str, str] = {}
    digest_items: list[dict] = []
    for item in extensions_catalog():
        if not item["enabled"] or not item["exists"]:
            continue
        p = Path(item["path"])
        paths.append(p)
        env = item.get("env") or {}
        for k, v in env.items():
            if k.upper() not in _EXT_BLOCKED_ENV_KEYS and v:
                merged_env[k] = v
        digest_items.append(
            {
                "id": item["id"],
                "path": str(p),
                "mtime": _stamp(p),
                "env": sorted(env.items()),
            }
        )
    raw = json.dumps(digest_items, ensure_ascii=False, sort_keys=True)
    fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return tuple(paths), merged_env, fingerprint


# 校验并持久化单个扩展的启用状态与环境变量到 settings.json。
def save_extension_config(
    ext_id: str,
    *,
    enabled: bool,
    env: dict[str, str] | None = None,
) -> dict:
    target_id = str(ext_id or "").strip()
    catalog = extensions_catalog()
    matched = next((item for item in catalog if item["id"] == target_id), None)
    if matched is None:
        raise ValueError(f"扩展不存在：{target_id}")
    if enabled and not matched["exists"]:
        raise ValueError(f"扩展文件缺失：{matched['path']}")
    cleaned_env = _normalize_ext_env(env if env is not None else matched.get("env", {}))
    settings = deepcopy(_document(DEFAULTS))
    ext_map = settings.get("extensions")
    if not isinstance(ext_map, dict):
        ext_map = {}
    ext_map[target_id] = {
        "enabled": bool(enabled),
        "env": cleaned_env,
    }
    settings["extensions"] = ext_map
    save_object(DEFAULTS, settings)
    return next(item for item in extensions_catalog() if item["id"] == target_id)


def project_paths() -> list[str]:
    return [item["path"] for item in projects()]


def project_name(path: str) -> str:
    key = str(Path(path)).casefold() if path else ""
    for item in projects():
        if str(Path(item["path"])).casefold() == key:
            return item["name"]
    return Path(path).name if path else ""


# 放在文件末尾：resolve_binary 依赖上面定义的 read_object 与 discover_runners
BINARY = resolve_binary()
