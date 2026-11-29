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
from pathlib import Path
from typing import Any, Dict, Optional

from . import context

SOURCE_DIR = "tickets"
SOURCE_FILE = "ticket-state.json"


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


# --------------------------------------------------------------------- 读写
def read_source(root: Path, ticket_id: str) -> Optional[Dict[str, Any]]:
    path = source_path(root, ticket_id)
    if not path.is_file():
        return None
    data = context.load_json(path, None)
    return data if isinstance(data, dict) else None


def write_source(root: Path, ticket_id: str, state: Dict[str, Any]) -> Path:
    """确定性写回：键排序 + 固定缩进，保证同一份状态产生同一串字节。"""
    if not isinstance(state, dict):
        raise ValueError("state 必须是对象")
    payload = dict(state)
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
    """先写源，再重建投影。任何调用方都不该绕过这里直接写投影。"""
    source = write_source(root, ticket_id, state)
    projection = project(root, ticket_id, state)
    return {"ok": True, "source": str(source), "projection": str(projection)}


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
