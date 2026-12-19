"""技能与本地命令清单层：扫描、解析 Frontmatter、临时重命名注销/恢复与本地命令预发现。

处于 config / data 同层，仅依赖标准库与 kernel，保证仓库单向依赖。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .kernel import PROFILE

BUILTIN_COMMANDS: tuple[dict[str, str], ...] = (
    {"name": "compact", "description": "压缩当前会话上下文，节省窗口配额", "source": "workbench", "group": "命令"},
    {"name": "fork", "description": "从当前分支末尾复制出一个新会话", "source": "workbench", "group": "命令"},
    {"name": "new", "description": "新建一个空白对话线程", "source": "workbench", "group": "命令"},
    {"name": "context", "description": "查看当前上下文 Token 占用分布", "source": "builtin", "group": "命令"},
    {"name": "usage", "description": "查看本轮与累计模型用量", "source": "builtin", "group": "命令"},
    {"name": "session", "description": "查看当前会话标识与存档信息", "source": "builtin", "group": "命令"},
    {"name": "reload", "description": "重新加载技能与提示词模板", "source": "builtin", "group": "命令"},
    {"name": "name", "description": "读取或设置当前原生会话名称", "source": "builtin", "group": "命令"},
)

_DISABLED_SUFFIX = ".disabled"


@dataclass(frozen=True)
class SkillEntry:
    name: str
    description: str
    path: str
    root: str
    source: str
    source_label: str
    enabled: bool
    kind: str  # "dir" | "file" | "dotdir"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_quotes(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        return text[1:-1].strip()
    return text


def parse_frontmatter(text: str, fallback_name: str = "") -> tuple[str, str]:
    """安全解析 SKILL.md 头部 YAML Frontmatter，仅提取 name 与 description。"""
    raw = str(text or "")
    lines = raw.splitlines()
    name = fallback_name
    description = ""
    if lines and lines[0].strip() == "---":
        fm_lines: list[str] = []
        closed = False
        for line in lines[1:]:
            if line.strip() == "---":
                closed = True
                break
            fm_lines.append(line)
        if closed:
            idx = 0
            while idx < len(fm_lines):
                line = fm_lines[idx]
                if not line.strip() or line.lstrip().startswith("#"):
                    idx += 1
                    continue
                if ":" in line and not line.startswith((" ", "\t")):
                    key, _, rest = line.partition(":")
                    k = key.strip().lower()
                    val = rest.strip()
                    if val in {"|", ">", "|-", ">-"}:
                        block: list[str] = []
                        idx += 1
                        while idx < len(fm_lines) and (
                            not fm_lines[idx].strip()
                            or fm_lines[idx].startswith((" ", "\t"))
                        ):
                            block.append(fm_lines[idx].strip())
                            idx += 1
                        joined = " ".join(part for part in block if part).strip()
                        if k == "name" and joined:
                            name = joined
                        elif k == "description" and joined:
                            description = joined
                        continue
                    cleaned = _strip_quotes(val)
                    if k == "name" and cleaned:
                        name = cleaned
                    elif k == "description" and cleaned:
                        description = cleaned
                idx += 1
            return name[:120], description[:400]

    # 无 frontmatter 时提取首段非标题说明行
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        description = stripped[:240]
        break
    return name[:120], description[:400]


def skill_scan_roots(cwd: str = "") -> list[tuple[str, str, Path]]:
    """按优先级返回可扫描的技能根目录列表。"""
    roots: list[tuple[str, str, Path]] = []
    seen: set[Path] = set()

    def _add(source: str, label: str, folder: Path) -> None:
        try:
            key = folder.resolve()
        except OSError:
            key = folder
        if key in seen:
            return
        seen.add(key)
        roots.append((source, label, folder))

    clean_cwd = str(cwd or "").strip()
    if clean_cwd:
        base = Path(clean_cwd)
        _add("project-pi", "项目 .pi", base / ".pi" / "skills")
        _add("project-agents", "项目 .agents", base / ".agents" / "skills")
        _add("project-agent", "项目 .agent", base / ".agent" / "skills")

    _add("profile-pi", "工作台", PROFILE / "skills")
    _add("global-agents", "全局共享", Path.home() / ".agents" / "skills")
    _add("global-pi", "全局 Pi", Path.home() / ".pi" / "agent" / "skills")
    return roots


def project_skill_dirs(cwd: str = "") -> tuple[Path, ...]:
    """返回需要作为 `--skill <dir>` 传给 pi-rust 的目录（项目级 + ~/.pi/agent/skills）。"""
    out: list[Path] = []
    candidates: list[Path] = []
    clean_cwd = str(cwd or "").strip()
    if clean_cwd:
        base = Path(clean_cwd)
        candidates.extend(
            [base / ".pi" / "skills", base / ".agents" / "skills", base / ".agent" / "skills"]
        )
    candidates.append(Path.home() / ".pi" / "agent" / "skills")
    for folder in candidates:
        if folder.is_dir():
            out.append(folder)
    return tuple(out)


def _read_skill_meta(file_path: Path, fallback_name: str) -> tuple[str, str]:
    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")[:32768]
    except OSError:
        return fallback_name, ""
    return parse_frontmatter(content, fallback_name)


def list_skills(cwd: str = "", *, extra_roots: list[tuple[str, str, Path]] | None = None) -> list[SkillEntry]:
    """扫描所有技能目录（含启用与临时重命名注销态）。"""
    roots = extra_roots if extra_roots is not None else skill_scan_roots(cwd)
    items: list[SkillEntry] = []
    for source, source_label, root_dir in roots:
        if not root_dir.is_dir():
            continue
        try:
            children = sorted(root_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            if child.is_dir():
                is_dot = child.name.startswith(".")
                active_md = child / "SKILL.md"
                disabled_md = child / f"SKILL.md{_DISABLED_SUFFIX}"
                fallback = child.name.lstrip(".")
                if fallback.endswith(_DISABLED_SUFFIX):
                    fallback = fallback[: -len(_DISABLED_SUFFIX)] or child.name
                if active_md.is_file():
                    name, desc = _read_skill_meta(active_md, fallback)
                    items.append(
                        SkillEntry(
                            name=name,
                            description=desc,
                            path=str(active_md),
                            root=str(child),
                            source=source,
                            source_label=source_label,
                            enabled=not is_dot,
                            kind="dotdir" if is_dot else "dir",
                        )
                    )
                elif disabled_md.is_file():
                    name, desc = _read_skill_meta(disabled_md, fallback)
                    items.append(
                        SkillEntry(
                            name=name,
                            description=desc,
                            path=str(disabled_md),
                            root=str(child),
                            source=source,
                            source_label=source_label,
                            enabled=False,
                            kind="dir",
                        )
                    )
            elif child.is_file():
                low = child.name.lower()
                if low.endswith(".md") and not child.name.startswith("."):
                    fallback = child.stem
                    name, desc = _read_skill_meta(child, fallback)
                    items.append(
                        SkillEntry(
                            name=name,
                            description=desc,
                            path=str(child),
                            root=str(child),
                            source=source,
                            source_label=source_label,
                            enabled=True,
                            kind="file",
                        )
                    )
                elif low.endswith(f".md{_DISABLED_SUFFIX}"):
                    base_name = child.name[: -len(_DISABLED_SUFFIX)]
                    fallback = Path(base_name).stem
                    name, desc = _read_skill_meta(child, fallback)
                    items.append(
                        SkillEntry(
                            name=name,
                            description=desc,
                            path=str(child),
                            root=str(child),
                            source=source,
                            source_label=source_label,
                            enabled=False,
                            kind="file",
                        )
                    )
    return items


def is_managed_skill_path(path_str: str, cwd: str = "", *, extra_roots: list[tuple[str, str, Path]] | None = None) -> bool:
    """校验路径必须位于允许管理的技能目录下，防止越界重命名或读取。"""
    try:
        resolved = Path(path_str).expanduser().resolve()
    except OSError:
        return False
    roots = extra_roots if extra_roots is not None else skill_scan_roots(cwd)
    for _, _, root_dir in roots:
        if not root_dir.is_dir():
            continue
        try:
            if resolved.is_relative_to(root_dir.resolve()):
                return True
        except OSError:
            continue
    return False


def toggle_skill(
    skill_path: str,
    enable: bool,
    cwd: str = "",
    *,
    extra_roots: list[tuple[str, str, Path]] | None = None,
) -> SkillEntry:
    """通过临时重命名注销（disabled）或恢复（enabled）技能。

    实测 pi-rust 对 SKILL.md -> SKILL.md.disabled、foo.md -> foo.md.disabled
    与 .dotdir 均会正确忽略；恢复时还原原文件名。
    """
    if not is_managed_skill_path(skill_path, cwd, extra_roots=extra_roots):
        raise ValueError("技能路径不在允许的管理目录内")
    target = Path(skill_path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"技能文件不存在：{target}")

    parent = target.parent
    fname = target.name

    if enable:
        if parent.name.startswith(".") and fname == "SKILL.md":
            # 兼容历史 dotdir 隐藏目录恢复
            new_dir = parent.with_name(parent.name.lstrip("."))
            if new_dir.exists():
                raise FileExistsError(f"目标目录已存在，无法恢复：{new_dir.name}")
            parent.rename(new_dir)
            new_path = new_dir / "SKILL.md"
        elif fname.endswith(_DISABLED_SUFFIX):
            new_path = target.with_name(fname[: -len(_DISABLED_SUFFIX)])
            if new_path.exists():
                raise FileExistsError(f"目标文件已存在，无法恢复：{new_path.name}")
            target.rename(new_path)
        else:
            new_path = target
    else:
        if not fname.endswith(_DISABLED_SUFFIX):
            new_path = target.with_name(fname + _DISABLED_SUFFIX)
            if new_path.exists():
                raise FileExistsError(f"注销备份文件已存在：{new_path.name}")
            target.rename(new_path)
        else:
            new_path = target

    # 若之前为 dotdir 且现在禁用文件名，统一回到新路径扫描返回最新 Entry
    refreshed = list_skills(cwd, extra_roots=extra_roots)
    resolved_new = str(new_path.resolve())
    for item in refreshed:
        try:
            if str(Path(item.path).resolve()) == resolved_new:
                return item
        except OSError:
            continue
    fallback_name = new_path.parent.name if new_path.name.startswith("SKILL.md") else new_path.stem
    name, desc = _read_skill_meta(new_path, fallback_name)
    return SkillEntry(
        name=name,
        description=desc,
        path=str(new_path),
        root=str(new_path.parent if new_path.name.startswith("SKILL.md") else new_path),
        source="local",
        source_label="技能",
        enabled=enable,
        kind="dir" if new_path.name.startswith("SKILL.md") else "file",
    )


def local_command_catalog(cwd: str = "") -> list[dict[str, str]]:
    """无需启动运行器进程即可秒级返回的本地命令 + 已启用技能 + 提示词模板列表。"""
    entries: list[dict[str, str]] = [dict(item) for item in BUILTIN_COMMANDS]
    seen_names: set[str] = {item["name"] for item in entries}

    for skill in list_skills(cwd):
        if not skill.enabled:
            continue
        cmd_name = f"skill:{skill.name}"
        if cmd_name in seen_names:
            continue
        seen_names.add(cmd_name)
        entries.append(
            {
                "name": cmd_name,
                "skillName": skill.name,
                "description": skill.description or f"{skill.source_label}技能",
                "source": "skill",
                "group": "技能",
                "path": skill.path,
            }
        )

    prompt_dirs: list[Path] = []
    if str(cwd or "").strip():
        prompt_dirs.append(Path(cwd) / ".pi" / "prompts")
    prompt_dirs.extend([PROFILE / "prompts", Path.home() / ".pi" / "agent" / "prompts"])
    for pdir in prompt_dirs:
        if not pdir.is_dir():
            continue
        try:
            files = sorted(pdir.glob("*.md"), key=lambda p: p.name.lower())
        except OSError:
            continue
        for md in files:
            pname = md.stem
            if not pname or pname in seen_names:
                continue
            seen_names.add(pname)
            _, desc = _read_skill_meta(md, pname)
            entries.append(
                {
                    "name": pname,
                    "description": desc or "提示词模板",
                    "source": "prompt",
                    "group": "模板",
                    "path": str(md),
                }
            )
    return entries


def merge_command_catalog(
    runtime_commands: list[dict[str, Any]] | None,
    cwd: str = "",
) -> list[dict[str, str]]:
    """合并运行器实时 get_commands 结果与本地工作台命令，去重并按分组归类。"""
    merged: dict[str, dict[str, str]] = {}
    for item in local_command_catalog(cwd):
        merged[item["name"]] = dict(item)

    if runtime_commands:
        # 运行器在线时，其返回的 skill 集合代表当前真实已加载状态（临时重命名注销后以真实结果为准）
        active_runtime_skills = {
            str(entry.get("name") or "").strip()
            for entry in runtime_commands
            if isinstance(entry, dict) and str(entry.get("source") or "") == "skill"
        }
        if active_runtime_skills:
            for key in [k for k, v in merged.items() if v.get("source") == "skill"]:
                if key not in active_runtime_skills:
                    merged.pop(key, None)

        for entry in runtime_commands:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            source = str(entry.get("source") or "extension").strip() or "extension"
            src_info = entry.get("sourceInfo") if isinstance(entry.get("sourceInfo"), dict) else {}
            path = str(src_info.get("path") or entry.get("path") or "").strip()
            desc = str(entry.get("description") or "").strip()
            if source == "skill" or name.startswith("skill:"):
                skill_name = name.removeprefix("skill:").strip()
                group = "技能"
            elif source == "prompt":
                skill_name = ""
                group = "模板"
            else:
                skill_name = ""
                group = "命令"
            existing = merged.get(name) or {}
            merged[name] = {
                "name": name,
                "skillName": skill_name or existing.get("skillName", ""),
                "description": desc or existing.get("description", ""),
                "source": source,
                "group": group,
                "path": path or existing.get("path", ""),
            }

    group_order = {"命令": 0, "模板": 1, "技能": 2}
    return sorted(
        merged.values(),
        key=lambda item: (group_order.get(item.get("group", "命令"), 9), item["name"].lower()),
    )


_SKILL_LINK_RE = re.compile(r"\[\$([A-Za-z0-9_.-]+)\]\(([^)\r\n]+)\)")
_SKILL_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_$/\[])\$([A-Za-z0-9_.-]+)(?![A-Za-z0-9_.:-])")
_FENCE_OR_LINK_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`|\[\$[A-Za-z0-9_.-]+\]\([^)\r\n]+\)")


def extract_skill_bindings(text: str) -> tuple[str, dict[str, str]]:
    """将已展开的 `[$name](path)` 折叠回 `$name` 并返回 `{name: path}` 映射，供回撤编辑还原。"""
    bindings: dict[str, str] = {}

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        path = match.group(2).strip()
        if name and path:
            bindings.setdefault(name, path)
        return f"${name}"

    collapsed = _SKILL_LINK_RE.sub(_replace, str(text or ""))
    return collapsed, bindings


def expand_skill_mentions(
    text: str,
    bindings: dict[str, str] | None = None,
    cwd: str = "",
) -> str:
    """将草稿里的 `$skill` 绑定并展开为 `[$skill](path)`，跳过代码块与已有链接。"""
    raw = str(text or "")
    if "$" not in raw:
        return raw

    known: dict[str, str] = {}
    for skill in list_skills(cwd):
        if skill.enabled:
            known.setdefault(skill.name, skill.path)
            known.setdefault(skill.name.casefold(), skill.path)

    if isinstance(bindings, dict):
        for k, v in bindings.items():
            name = str(k or "").lstrip("$").strip()
            path_str = str(v or "").strip()
            if not name or not path_str:
                continue
            if is_managed_skill_path(path_str, cwd) and Path(path_str).is_file():
                known[name] = path_str
                known[name.casefold()] = path_str

    if not known:
        return raw

    def _replace_segment(segment: str) -> str:
        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            target = known.get(name) or known.get(name.casefold())
            if not target:
                return match.group(0)
            return f"[${name}]({target})"

        return _SKILL_TOKEN_RE.sub(_sub, segment)

    out: list[str] = []
    pos = 0
    for protected in _FENCE_OR_LINK_RE.finditer(raw):
        out.append(_replace_segment(raw[pos : protected.start()]))
        out.append(protected.group(0))
        pos = protected.end()
    out.append(_replace_segment(raw[pos:]))
    return "".join(out)


def read_skill_content(skill_path: str, cwd: str = "") -> tuple[SkillEntry | None, str]:
    """安全读取受管技能的 SKILL.md 正文，越界或缺失时抛出 ValueError / FileNotFoundError。"""
    if not is_managed_skill_path(skill_path, cwd):
        raise ValueError("技能路径不在允许的管理目录内")
    target = Path(skill_path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"技能文件不存在：{target.name}")
    content = target.read_text(encoding="utf-8", errors="replace")[:524288]
    matched = None
    target_str = str(target)
    for item in list_skills(cwd):
        try:
            if str(Path(item.path).resolve()) == target_str:
                matched = item
                break
        except OSError:
            continue
    return matched, content
