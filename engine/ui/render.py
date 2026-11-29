"""把进度快照渲染成单文件 HTML。

不引前端框架、不引 CDN：插件运行时只保证有 Python，装个插件不该顺带装一套前端工程。
所有数据在渲染时内联进 HTML，页面本身不发起任何请求，也就不存在「读到缓存」的问题。
"""

from __future__ import annotations

import html
import json
from typing import Any, Dict, List

_STATE_LABEL = {
    "pending": "未到达",
    "running": "进行中",
    "passed": "已通过",
    "unverified": "未验证",
    "blocked": "阻塞",
}

_ORIGIN_LABEL = {
    "implementation": "实现",
    "environment": "环境",
    "evidence": "证据",
}

_LEVEL_LABEL = {
    "verified": "已验证",
    "locally_verified": "本地验证",
    "reported": "自述",
}

_CSS = """
:root{--fg:#1f2328;--muted:#6b7280;--line:#e5e7eb;--bg:#fff;--panel:#fafafa;
--ok:#15803d;--warn:#b45309;--bad:#b91c1c;--run:#1d4ed8;--idle:#9ca3af}
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;color:var(--fg);background:var(--bg)}
header{padding:20px 28px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{margin:0 0 6px;font-size:20px}
h2{margin:28px 0 12px;font-size:16px}
.meta{color:var(--muted);font-size:12px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.chip{border:1px solid var(--line);border-radius:999px;padding:2px 10px;font-size:12px;background:#fff}
.chip b{font-weight:600}
main{padding:8px 28px 60px;max-width:1100px}
.card{border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:12px 0;background:#fff}
.card.attn{border-color:#fca5a5}
.card h3{margin:0 0 6px;font-size:15px}
.card h3 a{color:inherit;text-decoration:none}
.card h3 a:hover{text-decoration:underline}
.row{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;align-items:baseline}
.bar{position:relative;height:10px;border-radius:6px;background:#eef0f3;overflow:hidden;margin:10px 0 6px}
.bar i{position:absolute;left:0;top:0;bottom:0;background:#c7d2fe}
.bar i.v{background:var(--ok)}
.bar i.p{background:var(--run);opacity:.45}
.stages{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}
.stage{flex:1 1 110px;border:1px solid var(--line);border-radius:8px;padding:6px 8px;font-size:12px;background:#fff}
.stage.passed{border-color:#86efac;background:#f0fdf4}
.stage.unverified{border-color:#fcd34d;background:#fffbeb}
.stage.blocked{border-color:#fca5a5;background:#fef2f2}
.stage.running{border-color:#bfdbfe;background:#eff6ff}
.stage.pending{opacity:.55}
.stage .k{font-weight:600}
table{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500}
small.note{display:block;margin-top:14px;color:var(--muted);font-size:12px}
"""


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _pct(value: Any) -> int:
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _page(title: str, body: str, project: Dict[str, Any], extra_head: str = "") -> str:
    chips = [
        f'<span class="chip">AWR 台账：<b>{_e(project.get("awr", "absent"))}</b></span>',
        f'<span class="chip">工单：<b>{_e(project.get("ticket_count", 0))}</b></span>',
        f'<span class="chip">需处理：<b>{_e(project.get("attention_count", 0))}</b></span>',
    ]
    evidence = project.get("evidence") or {}
    for key in ("verified", "locally_verified", "reported"):
        chips.append(
            f'<span class="chip">{_LEVEL_LABEL.get(key, key)} 证据：<b>{_e(evidence.get(key, 0))}</b></span>'
        )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(title)}</title><style>{_CSS}</style>{extra_head}</head>
<body>
<header>
  <h1>{_e(title)}</h1>
  <div class="meta">{_e(project.get("root", ""))} · 生成于 {_e(project.get("generated_at", ""))}</div>
  <div class="chips">{''.join(chips)}</div>
</header>
<main>{body}</main>
</body></html>
"""


def _stage_html(stage: Dict[str, Any]) -> str:
    state = str(stage.get("state", "pending"))
    issues = stage.get("issues") or {}
    counts = []
    for key, label in (("halted", "HALTED"), ("fail", "FAIL"), ("warn", "WARN")):
        if issues.get(key):
            counts.append(f"{label} {issues[key]}")
    label = _STATE_LABEL.get(state, state)
    detail = f"{label} · {' '.join(counts)}" if counts else label
    return (
        f'<div class="stage {_e(state)}">'
        f'<div class="k">{_e(stage.get("key"))} {_e(stage.get("name"))}</div>'
        f"<div>{_e(detail)}</div>"
        f"</div>"
    )


def _bar(ticket: Dict[str, Any]) -> str:
    verified = _pct(ticket.get("verified_pct", 0))
    progress = _pct(ticket.get("progress_pct", 0))
    return (
        f'<div class="bar" title="进度 {progress}% / 已验证 {verified}%">'
        f'<i class="p" style="width:{progress}%"></i>'
        f'<i class="v" style="width:{verified}%"></i>'
        f"</div>"
    )


def _evidence_table(entries: List[Dict[str, Any]]) -> str:
    if not entries:
        return '<p class="meta">项目里还没有 awr-evidence/*.json。</p>'
    out = ["<table><thead><tr><th>文件</th><th>键</th><th>级别</th><th>摘要</th></tr></thead><tbody>"]
    for entry in entries:
        level = str(entry.get("level") or "unknown")
        out.append(
            "<tr>"
            f'<td><code>{_e(entry.get("file"))}</code></td>'
            f'<td>{_e(entry.get("key"))}</td>'
            f'<td>{_e(_LEVEL_LABEL.get(level, level))}</td>'
            f'<td>{_e(entry.get("summary"))}</td>'
            "</tr>"
        )
    out.append("</tbody></table>")
    return "".join(out)


def _acceptance_table(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return '<p class="meta">没有阶段记录。</p>'
    out = [
        "<table><thead><tr><th>阶段</th><th>台账声称</th><th>本次实际</th><th>证据强度</th></tr></thead><tbody>"
    ]
    for row in rows:
        out.append(
            "<tr>"
            f'<td>{_e(row.get("key"))} {_e(row.get("name"))}</td>'
            f'<td>{_e(row.get("claimed"))}</td>'
            f'<td>{_e(row.get("actual"))}</td>'
            f'<td>{_e(row.get("evidence"))}</td>'
            "</tr>"
        )
    out.append("</tbody></table>")
    return "".join(out)


def render_issue(snapshot: Dict[str, Any], ticket: Dict[str, Any], index: int) -> Optional[str]:
    """检查项详情：把一条 issue 的 detail 原样摊开。"""
    rows = list(ticket.get("issues") or [])
    if index < 0 or index >= len(rows):
        return None
    issue = rows[index]
    project = dict(snapshot.get("project") or {})
    project["generated_at"] = snapshot.get("generated_at", "")
    detail = json.dumps(issue.get("detail") or {}, ensure_ascii=False, indent=2)
    body = [
        f'<p class="meta"><a href="/ticket/{_e(ticket.get("id"))}">← 返回 {_e(ticket.get("id"))}</a></p>',
        f'<h2><code>{_e(issue.get("code"))}</code></h2>',
        '<table><tbody>'
        f'<tr><th>级别</th><td>{_e(issue.get("severity"))}</td></tr>'
        f'<tr><th>来源</th><td>{_e(_ORIGIN_LABEL.get(str(issue.get("origin")), issue.get("origin")))}</td></tr>'
        f'<tr><th>阶段</th><td>{_e(issue.get("phase"))}</td></tr>'
        f'<tr><th>规则号</th><td>{_e(issue.get("rule") if issue.get("rule") is not None else "—")}</td></tr>'
        f'<tr><th>文件</th><td>{_e(issue.get("file") or "—")}</td></tr>'
        f'<tr><th>说明</th><td>{_e(issue.get("message"))}</td></tr>'
        "</tbody></table>",
        "<h2>detail</h2>",
        f'<pre style="background:#fafafa;border:1px solid #e5e7eb;border-radius:8px;padding:12px;'
        f'overflow:auto;font-size:12px">{_e(detail)}</pre>',
        '<small class="note">detail 是引擎原样返回的字段，页面不做解释。</small>',
    ]
    return _page(f"{ticket.get('id')} · {issue.get('code')}", "".join(body), project)


def render_overview(snapshot: Dict[str, Any]) -> str:
    """项目总览。"""
    project = dict(snapshot.get("project") or {})
    project["generated_at"] = snapshot.get("generated_at", "")
    tickets: List[Dict[str, Any]] = list(snapshot.get("tickets") or [])
    parts: List[str] = []
    attention = list(snapshot.get("attention") or [])
    if attention:
        parts.append("<h2>需要我处理</h2>")
        rows = ["<table><thead><tr><th>工单</th><th>为什么</th></tr></thead><tbody>"]
        for item in attention:
            reasons = "、".join(str(r) for r in item.get("reasons") or [])
            rows.append(
                "<tr>"
                f'<td><a href="/ticket/{_e(item.get("id"))}">{_e(item.get("id"))} · {_e(item.get("title"))}</a></td>'
                f"<td>{_e(reasons)}</td>"
                "</tr>"
            )
        rows.append("</tbody></table>")
        parts.append("".join(rows))
    parts.append("<h2>工单</h2>")
    if not tickets:
        parts.append('<p class="meta">还没有工单。先建一张：<code>ddp submit</code>。</p>')
    for ticket in tickets:
        attn = " attn" if (ticket.get("awaiting_confirmation") or ticket.get("gate_error")) else ""
        note = ""
        if ticket.get("gate_error"):
            note = f'<div class="meta">检查没跑起来：{_e(ticket["gate_error"].get("message", ""))}</div>'
        elif ticket.get("awaiting_confirmation"):
            note = '<div class="meta">等你确认</div>'
        parts.append(
            f'<div class="card{attn}">'
            f'<div class="row"><h3><a href="/ticket/{_e(ticket.get("id"))}">'
            f'{_e(ticket.get("id"))} · {_e(ticket.get("title"))}</a></h3>'
            f'<div class="meta">{_pct(ticket.get("progress_pct"))}% · 已验证 {_pct(ticket.get("verified_pct"))}%</div></div>'
            f'{_bar(ticket)}'
            f'<div class="meta">{_e(ticket.get("phase_name", ""))} · '
            f'{_e(ticket.get("next_action") or "—")}</div>'
            f"{note}"
            f"</div>"
        )
    parts.append(
        '<small class="note">进度按 stage_gate 的结果计算，不按 current_phase。'
        "「已验证」只代表检查真的跑过且通过，不代表业务结论正确。</small>"
    )
    parts.append("<h2>证据链</h2>")
    parts.append(_evidence_table(list(snapshot.get("evidence_files") or [])))
    return _page("数据开发 · 任务进度", "".join(parts), project)


def _issue_table(rows: List[Dict[str, Any]], origin: str = "", ticket_id: str = "") -> str:
    indexed = list(enumerate(rows))
    if origin:
        indexed = [(i, r) for i, r in indexed if r.get("origin") == origin]
    if not indexed:
        return '<p class="meta">没有符合条件的检查问题。</p>'
    out = ["<table><thead><tr><th>级别</th><th>代码</th><th>来源</th><th>位置</th><th>说明</th></tr></thead><tbody>"]
    for index, row in indexed:
        code = _e(row.get("code"))
        if ticket_id:
            code = f'<a href="/ticket/{_e(ticket_id)}/issue/{index}"><code>{code}</code></a>'
        else:
            code = f"<code>{code}</code>"
        out.append(
            "<tr>"
            f'<td>{_e(row.get("severity"))}</td>'
            f"<td>{code}</td>"
            f'<td>{_e(_ORIGIN_LABEL.get(str(row.get("origin")), row.get("origin")))}</td>'
            f'<td>{_e(row.get("file") or "—")}</td>'
            f'<td>{_e(row.get("message"))}</td>'
            "</tr>"
        )
    out.append("</tbody></table>")
    return "".join(out)


def render_ticket(snapshot: Dict[str, Any], ticket: Dict[str, Any], origin: str = "") -> str:
    """单张工单详情。"""
    project = dict(snapshot.get("project") or {})
    project["generated_at"] = snapshot.get("generated_at", "")
    stages = "".join(_stage_html(s) for s in ticket.get("stages") or [])
    body: List[str] = [
        f'<p class="meta"><a href="/">← 返回总览</a></p>',
        f'<div class="row"><h2 style="margin-top:8px">{_e(ticket.get("title"))}</h2>'
        f'<div class="meta">{_pct(ticket.get("progress_pct"))}% · 已验证 {_pct(ticket.get("verified_pct"))}%</div></div>',
        _bar(ticket),
        f'<p class="meta">当前：{_e(ticket.get("phase_name", ""))} · 下一步：{_e(ticket.get("next_action") or "—")}</p>',
        f'<h2>阶段</h2><div class="stages">{stages}</div>',
        f'<h2>验收对照</h2>{_acceptance_table(list(ticket.get("acceptance_rows") or []))}',
        f'<h2>检查问题</h2>{_issue_table(list(ticket.get("issues") or []), origin, str(ticket.get("id")))}',
    ]
    ticket_id = str(ticket.get("id") or "")
    mine = [
        e
        for e in (snapshot.get("evidence_files") or [])
        if ticket_id and ticket_id in f'{e.get("file", "")}{e.get("key", "")}{e.get("summary", "")}'
    ]
    body.append("<h2>证据链</h2>")
    if mine:
        body.append(_evidence_table(mine))
    else:
        total = len(snapshot.get("evidence_files") or [])
        body.append(
            f'<p class="meta">本工单没有绑定证据。项目里另有 {total} 条项目级证据，见总览页。</p>'
        )
    if ticket.get("gate_error"):
        body.append(
            f'<p class="meta">检查未执行：{_e(ticket["gate_error"].get("message", ""))}</p>'
        )
    transitions = ticket.get("transitions") or []
    if transitions:
        rows = ["<table><thead><tr><th>时间</th><th>转场</th><th>说明</th></tr></thead><tbody>"]
        for item in transitions:
            if not isinstance(item, dict):
                continue
            rows.append(
                "<tr>"
                f'<td>{_e(item.get("at") or item.get("timestamp") or "—")}</td>'
                f'<td>{_e(item.get("from", "—"))} → {_e(item.get("to", "—"))}</td>'
                f'<td>{_e(item.get("reason") or item.get("note") or "")}</td>'
                "</tr>"
            )
        rows.append("</tbody></table>")
        body.append("<h2>转场日志</h2>" + "".join(rows))
    body.append(
        '<small class="note">本页只读：不回写 _state.json，不做缓存，刷新即重算。</small>'
    )
    return _page(f"{ticket.get('id')} · 任务进度", "".join(body), project)


def render_not_found(snapshot: Dict[str, Any], ticket_id: str) -> str:
    project = dict(snapshot.get("project") or {})
    project["generated_at"] = snapshot.get("generated_at", "")
    body = (
        f'<p class="meta"><a href="/">← 返回总览</a></p>'
        f"<h2>找不到工单 {_e(ticket_id)}</h2>"
        '<p class="meta">检查 .data-dev/tickets/ 下是否存在该目录。</p>'
    )
    return _page("找不到工单", body, project)


def snapshot_json(snapshot: Dict[str, Any]) -> str:
    """给 --json 与 /snapshot.json 用的序列化。"""
    return json.dumps(snapshot, ensure_ascii=False, indent=2)
