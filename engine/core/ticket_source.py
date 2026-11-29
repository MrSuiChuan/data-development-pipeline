"""工单状态的源文件（source of truth）与投影（rebuildable projection）。

设计取舍：源文件用 JSON 而不是 YAML。仓库是纯标准库、声明下限 Python 3.9、没有 yaml
依赖；为了让「源文件可 diff、可 review」，格式要能被工具无歧义地写回，JSON 的确定性
序列化比手写 YAML emitter/parser 风险低。位置才是这次变更的要点：

    <项目>/tickets/<工单号>/ticket-state.json    ← 源。进版本库，人可改、可 review
    <项目>/.data-dev/tickets/<工单号>/_state.json ← 投影。由源重建，可随时丢弃

规则：
  * 读：优先源文件；源缺失时回落到投影（兼容老项目，不强制迁移）
  * 写：先写源，再重建投影；**不允许**只写投影
  * 手改投影不会生效——下一次读取仍以源为准，下一次写回会覆盖投影
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import context

SOURCE_DIR = "tickets"
SOURCE_FILE = "ticket-state.json"

# 源文件要进版本库、最终出现在公开仓库里，所以它属于"发布面"。
# 工单的描述、备注、下一步都是自由文本，粘贴一句带用户名的绝对路径就漏一次环境指纹，
# 因此在写入口就脱敏，而不是等到发布时再靠扫描器拦。
LOCAL_PATH = re.compile(
    r"[A-Za-z]:\\Users\\[^\\\s\"']+"
    r"|/mnt/[a-z]/Users/[^/\s\"']+"
    r"|/home/(?!hive/)[a-z][^/\s\"']*"
)
PRIVATE_IP = re.compile(
    r"\b(?:10(?:\.\d{1,3}){3}"
    r"|192\.168(?:\.\d{1,3}){2}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b"
)
REDACTIONS = ((LOCAL_PATH, "~"), (PRIVATE_IP, "<LAN-IP>"))


# --------------------------------------------------------------------- 路径
def project_root_of(directory: Path) -> Path:
    """从 ``<root>/.data-dev/tickets/<id>`` 往上找项目根。"""
    current = Path(directory).resolve()
    for parent in [current, *current.parents]:
        if parent.name == context.APP_DIR_NAME:
            return parent.parent
    # 不是标准布局时退到两级上级（调用方多半传的是 ticket 目录）
    return current.parent.parent


def source_path(root: Path, ticket_id: str) -> Path:
    return Path(root) / SOURCE_DIR / str(ticket_id) / SOURCE_FILE


def source_dir(root: Path, ticket_id: str) -> Path:
    return Path(root) / SOURCE_DIR / str(ticket_id)


def list_ticket_ids(root: Path) -> list:
    """源目录与投影目录里出现过的工单号（并集，源在前）。"""
    ids = []
    for base in (Path(root) / SOURCE_DIR, Path(root) / context.APP_DIR_NAME / context.TICKETS_DIR):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if child.is_dir() and child.name not in ids:
                ids.append(child.name)
    return ids


def redact_text(text: str) -> Tuple[str, List[Dict[str, str]]]:
    """把环境指纹换成占位符，返回（脱敏后文本, 命中清单）。幂等。"""
    hits: List[Dict[str, str]] = []
    result = text
    for pattern, placeholder in REDACTIONS:
        for match in pattern.finditer(result):
            hits.append({"placeholder": placeholder, "hit": match.group(0)})
        result = pattern.sub(placeholder, result)
    return result, hits


def _redact_obj(value: Any, where: str = "") -> Tuple[Any, List[Dict[str, str]]]:
    """递归脱敏。

    必须在**解码后的字符串**上做，不能对 JSON 文本做：源文件里路径的反斜杠会被
    转义成两个，用只写一个反斜杠的规则去搜 JSON 原文是搜不到的。
    """
    if isinstance(value, str):
        clean, hits = redact_text(value)
        for item in hits:
            item["field"] = where or "<root>"
        return clean, hits
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        hits: List[Dict[str, str]] = []
        for key, item in value.items():
            clean, found = _redact_obj(item, f"{where}.{key}" if where else str(key))
            out[key] = clean
            hits.extend(found)
        return out, hits
    if isinstance(value, list):
        items: List[Any] = []
        hits = []
        for index, item in enumerate(value):
            clean, found = _redact_obj(item, f"{where}[{index}]")
            items.append(clean)
            hits.extend(found)
        return items, hits
    return value, []


def _redact_state(state: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    clean, hits = _redact_obj(state)
    return clean, hits


def _iter_strings(value: Any, where: str = ""):
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _iter_strings(item, f"{where}.{key}" if where else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _iter_strings(item, f"{where}[{index}]")


def find_fingerprints(path: Path) -> List[Dict[str, Any]]:
    """只读检查一个源文件里有没有环境指纹（供 `ticket audit` 用）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, OSError, ValueError):
        return []
    found: List[Dict[str, Any]] = []
    for field, text in _iter_strings(data):
        for pattern, placeholder in REDACTIONS:
            for match in pattern.finditer(text):
                found.append(
                    {
                        "field": field or "<root>",
                        "placeholder": placeholder,
                        "hit": match.group(0),
                    }
                )
    return found


# --------------------------------------------------------------------- 读写
def read_source(root: Path, ticket_id: str) -> Optional[Dict[str, Any]]:
    path = source_path(root, ticket_id)
    if not path.is_file():
        return None
    data = context.load_json(path, None)
    return data if isinstance(data, dict) else None


def write_source(root: Path, ticket_id: str, state: Dict[str, Any]) -> Path:
    """确定性写回：键排序 + 固定缩进，保证同一份状态产生同一串字节。

    写之前先脱敏：源文件进版本库、会被推到公开仓库，不该带本机路径与内网地址。
    """
    if not isinstance(state, dict):
        raise ValueError("state 必须是对象")
    payload, _ = _redact_state(dict(state))
    payload["ticket"] = str(payload.get("ticket") or ticket_id)
    path = source_path(root, ticket_id)
    context.ensure_dir(path.parent)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def project(root: Path, ticket_id: str, state: Optional[Dict[str, Any]] = None) -> Path:
    """把源（或给定状态）渲染成 ``_state.json`` 投影。"""
    payload = state if isinstance(state, dict) else read_source(root, ticket_id)
    if not isinstance(payload, dict):
        raise FileNotFoundError(f"没有源文件可投影：{source_path(root, ticket_id)}")
    directory = context.ticket_dir(root, ticket_id)
    path = context.state_path(directory)
    context.ensure_dir(directory)
    context.write_json(path, payload)
    return path


# --------------------------------------------------------------------- 组合动作
def load(root: Path, ticket_id: str) -> Dict[str, Any]:
    """源优先，缺失时回落投影。"""
    data = read_source(root, ticket_id)
    if isinstance(data, dict):
        return data
    directory = context.ticket_dir(root, ticket_id)
    fallback = context.load_json(context.state_path(directory), {}) or {}
    return fallback if isinstance(fallback, dict) else {}


def save(root: Path, ticket_id: str, state: Dict[str, Any]) -> Dict[str, Any]:
    """先写源，再重建投影。任何调用方都不该绕过这里直接写投影。

    脱敏在写源之前做一次，投影用的是同一份脱敏后的状态——否则源与投影会不一致，
    `verify-source` 立刻报 diff。
    """
    clean, hits = _redact_state(dict(state))
    source = write_source(root, ticket_id, clean)
    projection = project(root, ticket_id, clean)
    result: Dict[str, Any] = {
        "ok": True,
        "source": str(source),
        "projection": str(projection),
    }
    if hits:
        result["redacted"] = hits
    return result


def audit(root: Path, ticket_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """检查源文件里的环境指纹（历史工单可能已经写进去了）。只读。"""
    ids = [ticket_id] if ticket_id else list_ticket_ids(root)
    findings: List[Dict[str, Any]] = []
    for tid in ids:
        path = source_path(root, tid)
        for item in find_fingerprints(path):
            findings.append({"ticket": tid, "path": str(path), **item})
    return findings


def redact_sources(root: Path, ticket_id: Optional[str] = None) -> Dict[str, Any]:
    """把已有源文件里的环境指纹换成占位符（audit 报出问题后的修复动作）。"""
    ids = [ticket_id] if ticket_id else list_ticket_ids(root)
    cleaned: List[Dict[str, Any]] = []
    for tid in ids:
        state = read_source(root, tid)
        if not isinstance(state, dict):
            continue
        clean, hits = _redact_state(state)
        if not hits:
            continue
        saved = save(root, tid, clean)
        cleaned.append({"ticket": tid, "hits": hits, "source": saved["source"]})
    return {"ok": True, "cleaned": cleaned}


def migrate(root: Path, ticket_id: str, overwrite: bool = False) -> Dict[str, Any]:
    """把已有的投影迁成源文件（老项目一次性动作）。"""
    directory = context.ticket_dir(root, ticket_id)
    projection = context.load_json(context.state_path(directory), {}) or {}
    if not isinstance(projection, dict) or not projection:
        return {
            "ok": False,
            "gate": "ticket_source_projection_missing",
            "ticket": ticket_id,
            "reason": f"没有 _state.json 可迁移：{context.state_path(directory)}",
        }
    existing = read_source(root, ticket_id)
    if isinstance(existing, dict) and not overwrite:
        return {
            "ok": False,
            "gate": "ticket_source_exists",
            "ticket": ticket_id,
            "reason": "源文件已存在；如确需用投影覆盖，加 --overwrite",
            "source": str(source_path(root, ticket_id)),
        }
    saved = save(root, ticket_id, projection)
    saved["migrated_from"] = str(context.state_path(directory))
    saved["ticket"] = ticket_id
    return saved


def sync(root: Path, ticket_id: str) -> Dict[str, Any]:
    """按源文件重建投影（手改投影后的修正动作）。"""
    state = read_source(root, ticket_id)
    if not isinstance(state, dict):
        return {
            "ok": False,
            "gate": "ticket_source_missing",
            "ticket": ticket_id,
            "reason": f"源文件缺失：{source_path(root, ticket_id)}；先跑 ticket migrate",
        }
    path = project(root, ticket_id, state)
    return {"ok": True, "ticket": ticket_id, "projection": str(path)}


def verify(root: Path, ticket_id: str) -> Dict[str, Any]:
    """比对源与投影，报告是否有字段不一致（不写任何文件）。"""
    state = read_source(root, ticket_id)
    if not isinstance(state, dict):
        return {
            "ok": False,
            "gate": "ticket_source_missing",
            "ticket": ticket_id,
            "reason": f"源文件缺失：{source_path(root, ticket_id)}",
        }
    directory = context.ticket_dir(root, ticket_id)
    projection = context.load_json(context.state_path(directory), {}) or {}
    diffs = []
    for key in sorted(set(state) | set(projection)):
        left, right = state.get(key), projection.get(key)
        if left != right:
            diffs.append({"field": key, "source": left, "projection": right})
    return {
        "ok": not diffs,
        "ticket": ticket_id,
        "in_sync": not diffs,
        "diffs": diffs,
        "source": str(source_path(root, ticket_id)),
        "projection": str(context.state_path(directory)),
    }
