"""只读进度快照层。

本模块把 AWR 的验收语义投影到数据开发插件：

* **进度按 ``stage_gate`` 的结果算，不按 ``current_phase`` 算** —— 转场了不等于过关。
* 阶段分五态（未到达 / 进行中 / 已通过 / 未验证 / 阻塞），``passed`` 与 ``unverified``
  必须能分开，否则页面会把「检查没过」和「检查没跑」显示成同一个绿条。
* 同时给出 ``progress_pct`` 与 ``verified_pct``：前者按 gate 系数累计，后者只算真正过关的部分。
  两个数不一样的地方就是风险点。

只读约定：本模块不写 ``_state.json``，不做缓存，每次调用现算。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from engine.core import context, validators

# 阶段五态
STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_PASSED = "passed"
STATE_UNVERIFIED = "unverified"
STATE_BLOCKED = "blocked"

# 各态对进度的贡献系数。passed 之外都不算满分：这是本模块存在的理由。
COEFFICIENT: Dict[str, float] = {
    STATE_PENDING: 0.0,
    STATE_RUNNING: 0.3,
    STATE_PASSED: 1.0,
    STATE_UNVERIFIED: 0.6,
    STATE_BLOCKED: 0.5,
}

# 权重按「错了要返工的代价」给，不按工作量。项目可在 engine/ui/weights.json 覆盖。
DEFAULT_WEIGHTS: Dict[str, int] = {
    "P0": 5,
    "P1": 20,
    "P2": 15,
    "P3": 20,
    "P4": 15,
    "P5": 15,
    "P6": 10,
}

WEIGHTS_FILE = "weights.json"
WEIGHTS_DIR = Path(__file__).resolve().parent

GateFn = Callable[[int, Path, Dict[str, Any]], Sequence[validators.Issue]]


def load_weights(root: Optional[Path] = None) -> Dict[str, int]:
    """读权重：先看项目内 ``engine/ui/weights.json``，再看默认值。"""
    candidates: List[Path] = []
    if root is not None:
        candidates.append(Path(root) / "engine" / "ui" / WEIGHTS_FILE)
    candidates.append(WEIGHTS_DIR / WEIGHTS_FILE)
    for path in candidates:
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    return {k: int(v) for k, v in data.items()}
        except (OSError, ValueError):
            continue
    return dict(DEFAULT_WEIGHTS)


def phase_keys() -> List[str]:
    return [f"P{i}" for i in range(len(DEFAULT_WEIGHTS))]


def _default_gate(phase: int, req_dir: Path, state: Dict[str, Any]) -> Sequence[validators.Issue]:
    return validators.stage_gate(phase, req_dir, state)


def _issue_row(issue: validators.Issue) -> Dict[str, Any]:
    return issue.to_dict()


def _gate_error_issue(phase: int, exc: BaseException) -> Dict[str, Any]:
    """检查本身没跑起来：按 AWR 的归法记成环境不可用，不是实现有问题。"""
    return {
        "code": "gate.environment_unavailable",
        "phase": phase,
        "severity": "WARN",
        "rule": None,
        "message": f"阶段检查未能执行：{type(exc).__name__}: {exc}",
        "file": None,
        "detail": {},
        "origin": "environment",
    }


def _classify_current(
    issues: Sequence[Dict[str, Any]], error: Optional[Dict[str, Any]]
) -> str:
    if error is not None:
        return STATE_UNVERIFIED
    if not issues:
        # gate 没挑出问题，但工单还没转场 —— 等确认这一步。
        return STATE_RUNNING
    if any(i["severity"] == "HALTED" for i in issues):
        return STATE_BLOCKED
    if all(i["origin"] == "environment" for i in issues):
        return STATE_BLOCKED
    return STATE_UNVERIFIED


def _stage_entry(
    index: int,
    key: str,
    current_phase: int,
    completed: Sequence[int],
    issues: Sequence[Dict[str, Any]],
    error: Optional[Dict[str, Any]],
    weights: Dict[str, int],
) -> Dict[str, Any]:
    """算一个阶段的五态。``index`` 是 phase 编号，``key`` 是权重表里的键。"""
    weight = weights.get(key, 0)
    if index > current_phase:
        state = STATE_PENDING
    elif index < current_phase:
        # 已经转过场：只有 completed 里有记录才算过关，否则是「转场了但没留通过凭据」。
        state = STATE_PASSED if index in completed else STATE_UNVERIFIED
    else:
        state = _classify_current(issues, error)

    # 检查结果只属于「当前阶段」：历史阶段没重新跑过 gate，未到达的阶段更没跑过。
    # 把当前阶段的问题摊到每个阶段卡上会让人以为老阶段还在报错。
    if index == current_phase:
        stage_issues = {
            "halted": sum(1 for i in issues if i["severity"] == "HALTED"),
            "fail": sum(1 for i in issues if i["severity"] == "FAIL"),
            "warn": sum(1 for i in issues if i["severity"] == "WARN"),
        }
        stage_rows = list(issues)
        stage_error = error
    else:
        stage_issues = {"halted": 0, "fail": 0, "warn": 0}
        stage_rows = []
        stage_error = None
    return {
        "key": key,
        "phase": index,
        "name": context.PHASE_NAMES.get(index, f"phase{index}"),
        "state": state,
        "weight": weight,
        "coefficient": COEFFICIENT.get(state, 0.0),
        "issues": stage_issues,
        "issue_rows": stage_rows,
        "gate_error": stage_error,
    }


def _acceptance_rows(
    stages: Sequence[Dict[str, Any]],
    current_phase: int,
    completed: Sequence[int],
    issues: Sequence[Dict[str, Any]],
    error: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """每个阶段一行：台账声称 / 本次实际 / 证据强度。

    这是 AWR 的 ``source_completed`` 与 ``verified_completed`` 之分落到阶段粒度：
    台账写了完成只算「声明」，本次 gate 真的跑过才算「已验证」。
    """
    halted = sum(1 for i in issues if i["severity"] == "HALTED")
    fail = sum(1 for i in issues if i["severity"] == "FAIL")
    warn = sum(1 for i in issues if i["severity"] == "WARN")

    rows: List[Dict[str, Any]] = []
    for stage in stages:
        index = int(stage.get("phase", 0))
        if index == 0:
            claimed = current_phase >= 1
            actual = "已提交" if claimed else "未提交"
            evidence = "—"
        elif index < current_phase:
            claimed = index in completed
            actual = "未重跑（按台账）"
            evidence = "仅声明" if claimed else "无"
        elif index == current_phase:
            claimed = index in completed
            if error is not None:
                actual = "检查未执行"
                evidence = "无"
            elif not issues:
                actual = "本次通过"
                evidence = "已验证"
            else:
                parts = []
                for label, count in (("HALTED", halted), ("FAIL", fail), ("WARN", warn)):
                    if count:
                        parts.append(f"{label} {count}")
                actual = " ".join(parts)
                evidence = "仅声明" if claimed else "无"
        else:
            claimed = False
            actual = "未到达"
            evidence = "无"
        rows.append(
            {
                "phase": index,
                "key": stage.get("key"),
                "name": stage.get("name"),
                "claimed": "已完成" if claimed else "未声明",
                "actual": actual,
                "evidence": evidence,
            }
        )
    return rows


def _evidence_index(root: Path) -> List[Dict[str, Any]]:
    """列出项目里的 AWR 证据文件，只做展示用。"""
    entries: List[Dict[str, Any]] = []
    evidence_dir = Path(root) / "awr-evidence"
    if not evidence_dir.is_dir():
        return entries
    for path in sorted(evidence_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        entries.append(
            {
                "file": path.name,
                "key": data.get("external_key") or data.get("work_item_key") or path.stem,
                "level": str(data.get("level") or "unknown"),
                "summary": data.get("summary") or "",
                "locator": data.get("locator") or "",
                "verified_at": data.get("verified_at"),
            }
        )
    return entries


def collect_ticket(
    root: Path,
    ticket_id: str,
    gate: Optional[GateFn] = None,
    weights: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """收集单张工单的快照。只读。"""
    root = Path(root)
    weights = weights or load_weights(root)
    req = context.req_dir(root, ticket_id)
    state = context.load_json(context.state_path(req), {}) or {}
    current_phase = int(state.get("current_phase", 0) or 0)
    completed = [int(x) for x in (state.get("completed") or [])]
    gate_fn: GateFn = gate or _default_gate

    # 只跑当前阶段的 gate：历史阶段以 completed 记录为准。
    # 这样一张工单只付一次检查成本，几十张工单的页面才跑得动。
    issues: List[Dict[str, Any]] = []
    error: Optional[Dict[str, Any]] = None
    if 1 <= current_phase <= 6:
        try:
            raw = gate_fn(current_phase, req, state)
            issues = [_issue_row(i) for i in raw]
        except Exception as exc:  # noqa: BLE001 - 检查跑不起来要如实记录，不能吞掉
            error = _gate_error_issue(current_phase, exc)

    stages: List[Dict[str, Any]] = []
    for index, key in enumerate(phase_keys()):
        if index == 0:
            # P0 是「工单已提交」，没有 gate；转场到 P1 即视为完成。
            weight = weights.get(key, 0)
            state_name = STATE_PASSED if current_phase >= 1 else STATE_RUNNING
            stages.append(
                {
                    "key": key,
                    "phase": 0,
                    "name": context.PHASE_NAMES.get(0, "phase0"),
                    "state": state_name,
                    "weight": weight,
                    "coefficient": COEFFICIENT[state_name],
                    "issues": {"halted": 0, "fail": 0, "warn": 0},
                    "issue_rows": [],
                    "gate_error": None,
                }
            )
            continue
        stages.append(
            _stage_entry(index, key, current_phase, completed, issues, error, weights)
        )

    total_weight = sum(s["weight"] for s in stages) or 1
    earned = sum(s["weight"] * s["coefficient"] for s in stages)
    verified = sum(s["weight"] for s in stages if s["state"] == STATE_PASSED)

    acceptance_rows = _acceptance_rows(stages, current_phase, completed, issues, error)

    next_action = (state.get("next_action") or "").strip()
    if not next_action:
        try:
            from engine.core import state as state_mod

            next_action = state_mod.next_action_for_phase(current_phase)
        except Exception:  # noqa: BLE001 - 旧工单可能没有这个模块
            next_action = ""

    transitions = state.get("transition_log") or []
    updated_at = None
    if isinstance(transitions, list) and transitions:
        last = transitions[-1]
        if isinstance(last, dict):
            updated_at = last.get("at") or last.get("timestamp")

    return {
        "id": ticket_id,
        "title": state.get("title") or state.get("ticket_title") or ticket_id,
        "phase": current_phase,
        "phase_name": context.PHASE_NAMES.get(current_phase, f"phase{current_phase}"),
        "finished": bool(state.get("finished")),
        "awaiting_confirmation": bool(state.get("awaiting_confirmation")),
        "progress_pct": round(earned / total_weight * 100),
        "verified_pct": round(verified / total_weight * 100),
        "stages": stages,
        "issues": issues,
        "gate_error": error,
        "next_action": next_action,
        "updated_at": updated_at,
        "evidence": list(state.get("evidence") or []),
        "acceptance_rows": acceptance_rows,
        "transitions": transitions if isinstance(transitions, list) else [],
    }


def needs_attention(ticket: Dict[str, Any]) -> bool:
    """是否要人处理：等确认 / 阻塞 / 检查没跑起来 / 有环境类问题。"""
    return bool(attention_reasons(ticket))


def attention_reasons(ticket: Dict[str, Any]) -> List[str]:
    """为什么需要人处理。给总览页和导出用，顺序按严重度。"""
    reasons: List[str] = []
    if ticket.get("gate_error"):
        reasons.append("检查没跑起来")
    for stage in ticket.get("stages") or []:
        if stage.get("state") == STATE_BLOCKED:
            reasons.append(f"{stage.get('key')} 阶段阻塞")
    if ticket.get("awaiting_confirmation"):
        reasons.append("等你确认")
    env = sum(1 for i in ticket.get("issues") or [] if i.get("origin") == "environment")
    if env:
        reasons.append(f"{env} 条环境类问题")
    return reasons


def resolve_root(start: Optional[Path] = None) -> Path:
    """找项目根：向上找到带 .data-dev 的目录，找不到就用当前目录。

    进度页面要在「还没建过工单」的仓库里也能打开，所以这里不抛异常。
    """
    current = Path(start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / ".data-dev").is_dir():
            return candidate
    return current


def collect_snapshot(root: Path, gate: Optional[GateFn] = None) -> Dict[str, Any]:
    """整个项目的快照。只读，每次现算。"""
    root = Path(root)
    weights = load_weights(root)

    try:
        ticket_ids = context.list_ticket_ids(root)
    except Exception:  # noqa: BLE001 - 没有 .data-dev 时按「零工单」处理，不报错
        ticket_ids = []

    tickets: List[Dict[str, Any]] = []
    for ticket_id in ticket_ids:
        try:
            tickets.append(collect_ticket(root, ticket_id, gate=gate, weights=weights))
        except Exception as exc:  # noqa: BLE001 - 单张坏掉不能拖垮整页
            tickets.append(
                {
                    "id": ticket_id,
                    "title": ticket_id,
                    "error": f"{type(exc).__name__}: {exc}",
                    "progress_pct": 0,
                    "verified_pct": 0,
                    "stages": [],
                    "issues": [],
                    "transitions": [],
                    "next_action": "",
                }
            )

    # 需要我处理的排前面，其余按更新时间倒序。
    tickets.sort(
        key=lambda t: (
            0 if needs_attention(t) else 1,
            str(t.get("updated_at") or ""),
        )
    )

    evidence_files = _evidence_index(root)
    evidence: Dict[str, int] = {"verified": 0, "locally_verified": 0, "reported": 0}
    for entry in evidence_files:
        level = str(entry.get("level") or "").lower()
        if level in evidence:
            evidence[level] += 1

    return {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "project": {
            "root": str(root),
            "awr": "present" if (root / ".awr").is_dir() else "absent",
            "evidence": evidence,
            "ticket_count": len(tickets),
            "attention_count": sum(1 for t in tickets if needs_attention(t)),
        },
        "attention": [
            {"id": t.get("id"), "title": t.get("title"), "reasons": attention_reasons(t)}
            for t in tickets
            if needs_attention(t)
        ],
        "evidence_files": evidence_files,
        "tickets": tickets,
    }


def format_markdown(snapshot: Dict[str, Any]) -> str:
    """把快照渲染成一页 Markdown，方便贴到工单或 issue。"""
    project = snapshot.get("project") or {}
    lines = [
        f"# 进度快照 · {snapshot.get('generated_at', '')}",
        "",
        f"- 工单 {project.get('ticket_count', 0)} 张，需要处理 {project.get('attention_count', 0)} 张",
        f"- AWR 台账：{project.get('awr', 'absent')}",
        "",
        "| 工单 | 阶段 | 进度 | 已验证 | 下一步 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for t in snapshot.get("tickets") or []:
        lines.append(
            "| {id} | {phase} | {p}% | {v}% | {n} |".format(
                id=t.get("id", ""),
                phase=t.get("phase_name", ""),
                p=t.get("progress_pct", 0),
                v=t.get("verified_pct", 0),
                n=(t.get("next_action") or "—").replace("|", "/"),
            )
        )
    return "\n".join(lines) + "\n"
