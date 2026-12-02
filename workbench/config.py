"""配置层：平台与运行器、模型服务商、项目、偏好、密钥。

全部是"用户可改、程序只读"的事实，没有会话状态，也没有界面。
数据源只有两个文件：runtime-data/settings.json 与 profiles/default/models.json。
"""

from __future__ import annotations

import json
import os
import platform
from copy import deepcopy
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .kernel import (
    BIN_ROOT,
    DEFAULTS,
    MODEL_PROTOCOLS,
    MODELS,
    VERSION,
    read_object,
    save_object,
    workspace_path,
)

THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")

# ── 平台与运行器 ──────────────────────────────────────────────────────────────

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

# 目标三元组 → 它能在哪个系统上运行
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
                found.append(
                    {
                        "id": entry.name,
                        "target": entry.name,
                        "label": entry.name,
                        "path": binary,
                        "matches_host": discovers_on_host(entry.name),
                    }
                )
        elif entry.is_file() and entry.name in {"pi", "pi.exe"}:
            target = PLATFORM_TARGET or "flat"
            found.append(
                {
                    "id": target,
                    "target": target,
                    "label": f"{target}（bin 根目录）",
                    "path": entry,
                    "matches_host": True,
                }
            )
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


def _is_executable(path: Path) -> bool:
    try:
        return os.access(path, os.X_OK)
    except OSError:
        return False


def binary_problem() -> str | None:
    """给出缺失、不可执行或平台不匹配的具体原因，正常时返回 None。"""
    chosen = runner_choice()
    path = BINARY
    if chosen and not path.is_file():
        return f"选择的运行器不存在：{path}"
    if chosen:
        target = next(
            (r["target"] for r in discover_runners() if r["id"] == chosen), chosen
        )
        if not discovers_on_host(target):
            return (
                f"已选择 {target} 运行器，但它不能在 {platform.system()} 上运行；"
                f"请切换到本机平台或在对应系统上使用"
            )
    if PLATFORM_TARGET is None and not chosen:
        return f"当前平台（{platform.system()} {platform.machine()}）没有对应的 pi-rust 发行包"
    if not path.is_file():
        return f"缺少运行器：{path}（可从 pi-rust {VERSION} 发行包解压后放到该位置）"
    if os.name != "nt" and not _is_executable(path):
        return f"运行器没有执行权限：{path}（chmod +x 后重试）"
    return None


def describe_platform() -> str:
    return f"{platform.system()} {platform.machine()} → {PLATFORM_TARGET or '不支持'}"


# ── 模型服务商 ────────────────────────────────────────────────────────────────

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
    if not isinstance(raw_models, list) or not raw_models or len(raw_models) > 200:
        raise ValueError("每个服务商应配置 1 至 200 个模型")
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
    if key:
        if key.startswith("!") or any(char in key for char in "\r\n\0"):
            raise ValueError("密钥不得包含凭据命令或控制字符")
        config["apiKey"] = key
    return config


def providers() -> dict:
    result = read_object(MODELS).get("providers", {})
    if not isinstance(result, dict):
        raise ValueError("模型配置中的服务商必须是对象")
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_model(model_key: str) -> str:
    provider, separator, model = model_key.partition("/")
    config = providers().get(provider, {})
    if not separator or not any(
        item.get("id") == model for item in config.get("models", [])
    ):
        raise ValueError("请选择一个已配置的模型")
    address = str(config.get("baseUrl") or "").rstrip("/")
    parsed = urlsplit(address)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("服务地址无效")
    key = str(config.get("apiKey") or "")
    headers = {"Content-Type": "application/json"}
    prompt = "Reply with OK."
    protocol = config.get("api")
    messages = [{"role": "user", "content": prompt}]
    if protocol == "anthropic-messages":
        suffix = "/messages"
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
        payload = {"model": model, "max_tokens": 32, "messages": messages}
    elif protocol == "openai-responses":
        suffix = "/responses"
        payload = {"model": model, "max_output_tokens": 32, "input": prompt}
    elif protocol == "openai-completions":
        suffix = "/chat/completions"
        payload = {"model": model, "max_tokens": 32, "messages": messages}
    else:
        raise ValueError("该服务商的协议不支持连通性检查")
    if key and protocol != "anthropic-messages":
        headers["Authorization"] = f"Bearer {key}"
    request = Request(
        address + suffix,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    start = monotonic()
    try:
        with build_opener(_NoRedirect()).open(request, timeout=12) as response:
            status = response.status
    except HTTPError as error:
        raise ValueError(f"服务返回状态 {error.code}") from None
    except (URLError, OSError):
        raise ValueError("无法连接服务或请求超时") from None
    return f"{model} 返回状态 {status}，耗时 {monotonic() - start:.1f} 秒"


def _as_int(value: object) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def disabled_models() -> frozenset[str]:
    raw = read_object(DEFAULTS).get("disabled_models")
    return (
        frozenset(item for item in raw if isinstance(item, str))
        if isinstance(raw, list)
        else frozenset()
    )


def save_enabled_models(enabled: list[str]) -> None:
    choices = {f"{entry['provider']}/{entry['id']}" for entry in public_catalog()}
    selected = set(enabled)
    if not selected <= choices:
        raise ValueError("模型清单已变化，请重新打开设置")
    if choices and not selected:
        raise ValueError("请至少启用一个模型")
    settings = read_object(DEFAULTS)
    settings["disabled_models"] = sorted(choices - selected)
    save_object(DEFAULTS, settings)


def public_catalog(*, enabled_only: bool = False) -> list[dict]:
    disabled = disabled_models() if enabled_only else frozenset()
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
        if f"{provider}/{model['id']}" not in disabled
    ]


def catalog_options() -> dict[str, str]:
    """下拉用的「服务商/模型 → 显示名」。"""
    return {
        f"{i['provider']}/{i['id']}": f"{i['name']} · {i['provider']}"
        for i in public_catalog()
    }


def save_provider(name: str, value: dict, new_key: str) -> None:
    if (
        not name
        or len(name) > 100
        or not all(
            char.isascii() and (char.isalnum() or char in "-_ .") for char in name
        )
        or " " in name
    ):
        raise ValueError("服务商标识仅支持英文字母、数字、点、下划线和短横线")
    target = providers()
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
    result = read_object(DEFAULTS)
    return {"cwd": str(result.get("cwd") or "")}


def save_cwd(cwd: str) -> None:
    data = read_object(DEFAULTS)
    data["cwd"] = str(workspace_path(cwd))
    save_object(DEFAULTS, data)


def recent() -> dict:
    """最近一次实际使用的模型与思考等级（新会话沿用）。"""
    value = read_object(DEFAULTS).get("recent")
    if not isinstance(value, dict):
        return {"model": "", "thinking": ""}
    return {
        "model": str(value.get("model") or ""),
        "thinking": str(value.get("thinking") or ""),
    }


def remember(model: str, thinking: str) -> None:
    """记下最近使用的选择；空值不覆盖已有记录。"""
    current = recent()
    model = str(model or "").strip()
    thinking = str(thinking or "").strip()
    if not model and not thinking:
        return
    if model == current["model"] and thinking == current["thinking"]:
        return
    data = read_object(DEFAULTS)
    data["recent"] = {
        "model": model or current["model"],
        "thinking": thinking or current["thinking"],
    }
    save_object(DEFAULTS, data)


def first_model() -> str:
    """配置里的第一个模型，用作兜底。"""
    for item in public_catalog(enabled_only=True):
        return f"{item['provider']}/{item['id']}"
    return ""


def resolve_model(candidate: str) -> str:
    """按「给定值 → 最近使用 → 第一个」的顺序挑一个可用模型。"""
    available = {f"{item['provider']}/{item['id']}" for item in public_catalog()}
    if candidate and candidate in available:
        return candidate
    latest = recent()["model"]
    if latest and latest in available and latest not in disabled_models():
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
    data = read_object(DEFAULTS)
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
    if not items:
        legacy = str(data.get("cwd") or "").strip()
        if legacy:
            items = [{"path": legacy, "name": Path(legacy).name or legacy}]
    return items


def _save_projects(items: list[dict]) -> None:
    data = read_object(DEFAULTS)
    data["projects"] = items
    data.pop("cwd", None)
    save_object(DEFAULTS, data)


def add_project(raw_path: str, name: str = "") -> dict:
    """挂载一个目录：路径必须存在，禁止指向运行数据目录，按绝对路径去重。"""
    path = workspace_path(raw_path)
    items = projects()
    key = str(path).casefold()
    for item in items:
        if str(Path(item["path"]).resolve()).casefold() == key:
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


def edit_project(raw_path: str, *, name: str | None = None, move: str = "") -> None:
    items = projects()
    key = Path(raw_path).resolve()
    index = next(
        (i for i, item in enumerate(items) if Path(item["path"]).resolve() == key), None
    )
    if index is None:
        raise ValueError("项目不存在")
    item = items[index]
    if name is not None:
        label = " ".join(name.split())[:80]
        if not label:
            raise ValueError("请输入项目名称")
        item["name"] = label
    if move == "pin":
        items.insert(0, items.pop(index))
    elif move == "up" and index > 0:
        items[index - 1], items[index] = items[index], items[index - 1]
    _save_projects(items)


def reorder_project(source: str, before: str) -> None:
    items = projects()
    paths = [item["path"] for item in items]
    if source not in paths or before not in paths:
        raise ValueError("项目列表已变化")
    if source == before:
        return
    project = items.pop(paths.index(source))
    destination = next(i for i, item in enumerate(items) if item["path"] == before)
    items.insert(destination, project)
    _save_projects(items)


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


def project_groups(items: list[dict]) -> list[tuple[str, list[dict]]]:
    groups: dict[tuple[str, str], list[dict]] = {}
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
        groups.setdefault(key, []).append(item)
    return [
        (
            Path(value).parent.name if kind == "repository" and len(group) > 1 else "",
            group,
        )
        for (kind, value), group in groups.items()
    ]


def appearance() -> dict[str, str]:
    settings = read_object(DEFAULTS).get("appearance")
    saved = settings if isinstance(settings, dict) else {}
    return {
        "density": "compact" if saved.get("density") == "compact" else "normal",
        "font": "large" if saved.get("font") == "large" else "normal",
        "language": str(saved["language"])
        if saved.get("language") in ("en", "zh-Hant")
        else "zh-Hans",
    }


def save_appearance(density: str, font: str, language: str) -> None:
    if (
        density not in {"normal", "compact"}
        or font not in {"normal", "large"}
        or language not in {"zh-Hans", "zh-Hant", "en"}
    ):
        raise ValueError("无效的外观设置")
    settings = read_object(DEFAULTS)
    settings["appearance"] = {"density": density, "font": font, "language": language}
    save_object(DEFAULTS, settings)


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
