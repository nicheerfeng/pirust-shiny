from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from pirust_config import (
    DEFAULTS,
    MODEL_PROTOCOLS,
    MODELS,
    WORKSPACE,
    read_object,
    save_object,
    workspace_path,
)

MODEL_FIELDS = {"id", "name", "input", "reasoning", "contextWindow", "maxTokens", "cost", "compat", "thinkingLevelMap"}


def normalize_provider(value: dict, key: str = "") -> dict:
    api = value.get("api")
    if api not in MODEL_PROTOCOLS:
        raise ValueError("不支持该模型协议")
    address = str(value.get("baseUrl", "")).strip()
    parsed = urlsplit(address)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("请输入不含凭据、查询参数或片段的服务地址")
    raw_models = value.get("models")
    if not isinstance(raw_models, list) or not raw_models or len(raw_models) > 200:
        raise ValueError("每个服务商应配置 1 至 200 个模型")
    models = []
    for item in raw_models:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise ValueError("模型必须包含标识")
        models.append({name: deepcopy(field) for name, field in item.items() if name in MODEL_FIELDS})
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


def public_catalog() -> list[dict]:
    return [
        {"provider": provider, "id": model["id"], "name": model.get("name") or model["id"],
         "vision": "image" in (model.get("input") or []), "reasoning": bool(model.get("reasoning")),
         "contextWindow": int(model.get("contextWindow") or 0)}
        for provider, config in providers().items()
        for model in config.get("models", [])
    ]


THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")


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
    for item in public_catalog():
        return f'{item["provider"]}/{item["id"]}'
    return ""


def resolve_model(candidate: str) -> str:
    """按「给定值 → 最近使用 → 第一个」的顺序挑一个可用模型。"""
    available = {f'{item["provider"]}/{item["id"]}' for item in public_catalog()}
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


def import_local_models(source: Path, *, include_keys: bool = False) -> tuple[int, int]:
    target = providers()
    imported = skipped = 0
    for name, value in read_object(source).get("providers", {}).items():
        if name in target or not isinstance(value, dict):
            skipped += 1
            continue
        key = value.get("apiKey", "") if include_keys else ""
        try:
            target[name] = normalize_provider(value, key if isinstance(key, str) and not key.startswith("!") else "")
        except ValueError:
            skipped += 1
        else:
            imported += 1
    if imported:
        save_object(MODELS, {"providers": target})
    return imported, skipped


def save_provider(name: str, value: dict, new_key: str) -> None:
    if not name or len(name) > 100 or not all(char.isascii() and (char.isalnum() or char in "-_ .") for char in name) or " " in name:
        raise ValueError("服务商标识仅支持英文字母、数字、点、下划线和短横线")
    target = providers()
    target[name] = normalize_provider(value, new_key or target.get(name, {}).get("apiKey", ""))
    save_object(MODELS, {"providers": target})


def delete_provider(name: str) -> None:
    """从配置中移除一个服务商（不动会话与存档）。"""
    target = providers()
    if name not in target:
        raise ValueError("服务商不存在")
    target.pop(name)
    save_object(MODELS, {"providers": target})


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
            items.append({
                "path": path,
                "name": str(entry.get("name") or Path(path).name or path),
            })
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
    entry = {"path": str(path), "name": " ".join((name or path.name or str(path)).split())[:80]}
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


def project_paths() -> list[str]:
    return [item["path"] for item in projects()]


def project_name(path: str) -> str:
    key = str(Path(path)).casefold() if path else ""
    for item in projects():
        if str(Path(item["path"])).casefold() == key:
            return item["name"]
    return Path(path).name if path else ""


def secret_values() -> tuple[str, ...]:
    try:
        return tuple(key for cfg in providers().values() if isinstance(cfg, dict)
                     and isinstance(key := cfg.get("apiKey"), str) and len(key) >= 8)
    except (OSError, ValueError):
        return ()


def scrub(text: str, secrets: tuple[str, ...] | None = None) -> str:
    for key in secret_values() if secrets is None else secrets:
        text = text.replace(key, "[凭据已隐藏]")
    return text
