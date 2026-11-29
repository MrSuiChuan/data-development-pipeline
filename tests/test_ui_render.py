"""渲染与服务的测试：页面能出内容、路由能回 200、导出能反序列化。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from engine.ui import progress, render, server


def _issue(code: str = "gate.rule_missing", origin: str = "implementation", severity: str = "FAIL"):
    return {
        "code": code,
        "phase": 1,
        "severity": severity,
        "message": f"问题 {code}",
        "rule": 1,
        "file": "p1_sds.md",
        "detail": {},
        "origin": origin,
    }


def _ticket(ticket_id: str = "T-0001") -> dict:
    return {
        "id": ticket_id,
        "title": "订单宽表",
        "current_phase": 3,
        "phase_name": "phase3-data-develop(数据研发)",
        "progress_pct": 62.5,
        "verified_pct": 40.0,
        "next_action": "写 p3_*.sql 并跑校验",
        "awaiting_confirmation": False,
        "gate_error": None,
        "needs_attention": True,
        "stages": [
            {"key": "P0", "name": "已提交", "state": "passed", "issues": {}},
            {"key": "P1", "name": "SDS", "state": "passed", "issues": {}},
            {"key": "P2", "name": "架构", "state": "passed", "issues": {}},
            {
                "key": "P3",
                "name": "研发",
                "state": "unverified",
                "issues": {"halted": 0, "fail": 1, "warn": 0},
            },
            {"key": "P4", "name": "测试", "state": "pending", "issues": {}},
            {"key": "P5", "name": "部署", "state": "pending", "issues": {}},
            {"key": "P6", "name": "语义", "state": "pending", "issues": {}},
        ],
        "issues": [_issue(), _issue("gate.environment_unavailable", "environment", "WARN")],
        "transitions": [{"at": "2026-11-29T10:00:00", "from": 2, "to": 3, "reason": "架构门通过"}],
    }


def _snapshot(tickets=None) -> dict:
    return {
        "project": {"root": "~/proj", "awr": "absent", "ticket_count": 1, "attention_count": 1},
        "generated_at": "2026-11-29T13:00:00",
        "evidence": {"verified": 1, "locally_verified": 2, "reported": 3},
        "tickets": [_ticket()] if tickets is None else tickets,
    }


def test_overview_has_ticket_and_percentages():
    html = render.render_overview(_snapshot())
    assert "T-0001" in html
    assert "订单宽表" in html
    assert "62" in html and "40" in html
    assert "/ticket/T-0001" in html


def test_overview_empty_state():
    html = render.render_overview(_snapshot(tickets=[]))
    assert "还没有工单" in html


def test_ticket_page_has_stage_issue_and_origin():
    html = render.render_ticket(_snapshot(), _ticket())
    assert "phase3-data-develop" in html
    assert "gate.rule_missing" in html
    assert "环境" in html and "实现" in html
    assert "只读" in html


def test_ticket_page_filters_by_origin():
    html = render.render_ticket(_snapshot(), _ticket(), origin="environment")
    assert "gate.environment_unavailable" in html
    assert "gate.rule_missing" not in html


def test_not_found_page():
    html = render.render_not_found(_snapshot(), "T-9999")
    assert "T-9999" in html


def test_snapshot_json_is_loadable():
    payload = render.snapshot_json(_snapshot())
    data = json.loads(payload)
    assert data["tickets"][0]["id"] == "T-0001"


@pytest.fixture()
def live_server(tmp_path: Path):
    root = tmp_path / "proj"
    (root / ".data-dev" / "tickets" / "T-0001").mkdir(parents=True)
    state = {
        "ticket": "T-0001",
        "title": "订单宽表",
        "current_phase": 0,
        "completed": [],
        "next_action": "补 SDS",
        "transition_log": [],
    }
    (root / ".data-dev" / "tickets" / "T-0001" / "_state.json").write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8"
    )
    httpd = server.serve(root, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        yield base
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def test_live_routes(live_server):
    status, body = _get(live_server + "/")
    assert status == 200
    assert "T-0001" in body

    status, body = _get(live_server + "/ticket/T-0001")
    assert status == 200
    assert "订单宽表" in body

    status, body = _get(live_server + "/snapshot.json")
    assert status == 200
    assert json.loads(body)["tickets"][0]["id"] == "T-0001"

    status, _ = _get(live_server + "/ticket/T-4040")
    assert status == 404


def test_collect_snapshot_is_stable(live_server, tmp_path: Path):
    """两次快照之间 _state.json 的字节必须一致（只读承诺）。"""
    root = tmp_path / "proj"
    state_file = root / ".data-dev" / "tickets" / "T-0001" / "_state.json"
    before = state_file.read_bytes()
    first = progress.collect_snapshot(root)
    second = progress.collect_snapshot(root)
    after = state_file.read_bytes()
    assert before == after
    assert first["tickets"][0]["id"] == second["tickets"][0]["id"]


def test_empty_project_degrades(tmp_path: Path):
    """没有 .data-dev 的仓库也要能出快照与导出，不抛异常。"""
    root = tmp_path / "fresh"
    root.mkdir()
    snapshot = progress.collect_snapshot(root)
    assert snapshot["tickets"] == []
    assert snapshot["project"]["awr"] == "absent"
    assert json.loads(render.snapshot_json(snapshot))["tickets"] == []
    assert "工单 0 张" in progress.format_markdown(snapshot)


def test_resolve_root_finds_data_dev(tmp_path: Path):
    root = tmp_path / "proj"
    nested = root / "engine" / "ui"
    (root / ".data-dev").mkdir(parents=True)
    nested.mkdir(parents=True)
    assert progress.resolve_root(nested) == root.resolve()


def test_server_on_empty_project_returns_200(tmp_path: Path):
    root = tmp_path / "fresh"
    root.mkdir()
    httpd = server.serve(root, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _get(f"http://127.0.0.1:{httpd.server_port}/")
        assert status == 200
        assert "还没有工单" in body
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_evidence_levels_are_counted(tmp_path):
    """awr-evidence/*.json 里的 level 要按三级信任分开计数，未知 level 不计。"""
    ev = tmp_path / "awr-evidence"
    ev.mkdir()
    for name, level in [("a.json", "verified"), ("b.json", "locally_verified"), ("c.json", "reported"), ("d.json", "unknown")]:
        (ev / name).write_text(json.dumps({"level": level}), encoding="utf-8")
    snapshot = progress.collect_snapshot(tmp_path)
    assert snapshot["project"]["evidence"] == {"verified": 1, "locally_verified": 1, "reported": 1}
    html = render.render_overview(snapshot)
    assert "已验证 证据：<b>1</b>" in html


def test_acceptance_rows_distinguish_claim_from_check(tmp_path):
    """台账声称 ≠ 本次验证：老阶段只算声明，当前阶段真跑过才算已验证。"""
    from engine.core import context
    from engine.ui import progress as p

    req = context.ticket_dir(tmp_path, "T-0200")
    req.mkdir(parents=True, exist_ok=True)
    context.write_json(
        context.state_path(req),
        {
            "ticket_id": "T-0200",
            "title": "宽表",
            "current_phase": 3,
            "completed": [1, 2],
            "next_action": "",
            "transition_log": [],
        },
    )
    ticket = p.collect_ticket(tmp_path, "T-0200", gate=lambda phase, req, state: [])
    rows = {r["phase"]: r for r in ticket["acceptance_rows"]}
    assert rows[1]["claimed"] == "已完成" and rows[1]["evidence"] == "仅声明"
    assert rows[3]["actual"] == "本次通过" and rows[3]["evidence"] == "已验证"
    assert rows[5]["actual"] == "未到达" and rows[5]["evidence"] == "无"


def test_overview_lists_evidence_chain(tmp_path):
    ev = tmp_path / "awr-evidence"
    ev.mkdir()
    (ev / "awr001-contract-fingerprint.json").write_text(
        json.dumps(
            {
                "external_key": "awr001-contract-fingerprint",
                "level": "locally_verified",
                "summary": "20 个用例通过",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    snapshot = progress.collect_snapshot(tmp_path)
    assert snapshot["evidence_files"][0]["key"] == "awr001-contract-fingerprint"
    html = render.render_overview(snapshot)
    assert "证据链" in html
    assert "本地验证" in html


def test_ticket_page_has_acceptance_table_and_evidence_note(live_server):
    status, body = _get(live_server + "/ticket/T-0001")
    assert status == 200
    assert "验收对照" in body
    assert "证据链" in body


def test_issue_detail_page(live_server):
    status, body = _get(live_server + "/ticket/T-0001/issue/0")
    # 该夹具的工单没有 issue，越界应 404
    assert status == 404


def test_issue_detail_renders_fields():
    snapshot = _snapshot()
    ticket = _ticket()
    html = render.render_issue(snapshot, ticket, 0)
    assert html is not None
    assert "gate.rule_missing" in html
    assert "detail" in html
    assert render.render_issue(snapshot, ticket, 99) is None
