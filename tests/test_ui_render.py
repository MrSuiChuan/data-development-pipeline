"""进度页面渲染层与 HTTP 路由的测试。

用 unittest 而不是 pytest：CI 跑 `python -m unittest discover -s tests`，
pytest 风格在这里不会被收集，`import pytest` 还会让整个 job 直接失败。
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from engine.ui import progress, render, server


def _issue(code: str = "gate.rule_missing", origin: str = "implementation", severity: str = "FAIL"):
    return {
        "code": code,
        "phase": 3,
        "severity": severity,
        "message": "缺规则号",
        "rule": None,
        "file": None,
        "detail": {"hint": "补 rule 字段"},
        "origin": origin,
    }


def _ticket(ticket_id: str = "T-0001") -> dict:
    return {
        "id": ticket_id,
        "title": "订单宽表",
        "current_phase": 3,
        "progress_pct": 52,
        "verified_pct": 40,
        "next_action": "P3 SQL 开发",
        "awaiting_confirmation": False,
        "finished": False,
        "gate_error": None,
        "stages": [
            {"key": "P0", "name": "submitted", "index": 0, "state": "passed", "issues": {"halted": 0, "fail": 0, "warn": 0}},
            {"key": "P1", "name": "sds", "index": 1, "state": "passed", "issues": {"halted": 0, "fail": 0, "warn": 0}},
            {"key": "P2", "name": "arch", "index": 2, "state": "passed", "issues": {"halted": 0, "fail": 0, "warn": 0}},
            {"key": "P3", "name": "dev", "index": 3, "state": "unverified", "issues": {"halted": 0, "fail": 1, "warn": 0}},
            {"key": "P4", "name": "test", "index": 4, "state": "pending", "issues": {"halted": 0, "fail": 0, "warn": 0}},
            {"key": "P5", "name": "deploy", "index": 5, "state": "pending", "issues": {"halted": 0, "fail": 0, "warn": 0}},
            {"key": "P6", "name": "semantic", "index": 6, "state": "pending", "issues": {"halted": 0, "fail": 0, "warn": 0}},
        ],
        "issues": [_issue(), _issue(code="sql.compliance.schedule", origin="environment", severity="WARN")],
        "acceptance_rows": [
            {"phase": 1, "name": "sds", "claimed": "已完成", "actual": "未重跑（按台账）", "evidence": "仅声明"},
            {"phase": 3, "name": "dev", "claimed": "未声明", "actual": "FAIL 1", "evidence": "无"},
        ],
        "transition_log": [{"at": "2026-11-29T10:00:00Z", "from": 2, "to": 3, "reason": "架构通过"}],
        "updated_at": "2026-11-29T10:00:00Z",
    }


def _snapshot(tickets=None) -> dict:
    tickets = tickets if tickets is not None else [_ticket()]
    return {
        "generated_at": "2026-11-29T14:00:00+08:00",
        "project": {
            "root": "/tmp/demo",
            "awr": "absent",
            "ticket_count": len(tickets),
            "attention_count": 0,
            "evidence": {"verified": 0, "locally_verified": 0, "reported": 0},
        },
        "tickets": tickets,
        "attention": [],
        "evidence_files": [],
    }


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


@contextmanager
def _serving(root: Path):
    httpd = server.serve(root, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _make_project(root: Path, ticket_id: str = "T-0001") -> Path:
    ticket_dir = root / ".data-dev" / "tickets" / ticket_id
    ticket_dir.mkdir(parents=True)
    state = {
        "ticket": ticket_id,
        "title": "订单宽表",
        "current_phase": 0,
        "completed": [],
        "next_action": "补 SDS",
        "transition_log": [],
    }
    (ticket_dir / "_state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return root


class PureRenderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_overview_has_ticket_and_percentages(self):
        html = render.render_overview(_snapshot())
        self.assertIn("T-0001", html)
        self.assertIn("52%", html)
        self.assertIn("40%", html)

    def test_overview_empty_state(self):
        html = render.render_overview(_snapshot(tickets=[]))
        self.assertIn("还没有工单", html)

    def test_ticket_page_has_stage_issue_and_origin(self):
        html = render.render_ticket(_snapshot(), _ticket(), "implementation")
        self.assertIn("订单宽表", html)
        self.assertIn("gate.rule_missing", html)
        self.assertIn("实现", html)

    def test_ticket_page_filters_by_origin(self):
        html = render.render_ticket(_snapshot(), _ticket(), "environment")
        self.assertIn("sql.compliance.schedule", html)
        self.assertNotIn("gate.rule_missing", html)

    def test_not_found_page(self):
        html = render.render_not_found(_snapshot(), "T-9999")
        self.assertIn("T-9999", html)
        self.assertIn("找不到", html)

    def test_snapshot_json_is_loadable(self):
        payload = render.snapshot_json(_snapshot())
        data = json.loads(payload)
        self.assertEqual(data["tickets"][0]["id"], "T-0001")

    def test_empty_project_degrades(self):
        """没有 .data-dev 的仓库也要能出快照与导出，不抛异常。"""
        root = self.root / "fresh"
        root.mkdir()
        snapshot = progress.collect_snapshot(root)
        self.assertEqual(snapshot["tickets"], [])
        self.assertEqual(snapshot["project"]["awr"], "absent")
        self.assertEqual(json.loads(render.snapshot_json(snapshot))["tickets"], [])
        self.assertIn("工单 0 张", progress.format_markdown(snapshot))

    def test_resolve_root_finds_data_dev(self):
        root = self.root / "proj"
        nested = root / "engine" / "ui"
        (root / ".data-dev").mkdir(parents=True)
        nested.mkdir(parents=True)
        self.assertEqual(progress.resolve_root(nested), root.resolve())

    def test_evidence_levels_are_counted(self):
        """awr-evidence/*.json 里的 level 要按三级信任分开计数，未知 level 不计。"""
        ev = self.root / "awr-evidence"
        ev.mkdir()
        for name, level in [
            ("a.json", "verified"),
            ("b.json", "locally_verified"),
            ("c.json", "reported"),
            ("d.json", "unknown"),
        ]:
            (ev / name).write_text(json.dumps({"level": level}), encoding="utf-8")
        snapshot = progress.collect_snapshot(self.root)
        self.assertEqual(
            snapshot["project"]["evidence"], {"verified": 1, "locally_verified": 1, "reported": 1}
        )
        html = render.render_overview(snapshot)
        self.assertIn("已验证 证据：<b>1</b>", html)

    def test_acceptance_rows_distinguish_claim_from_check(self):
        """台账声称 ≠ 本次验证：老阶段只算声明，当前阶段真跑过才算已验证。"""
        from engine.core import context

        req = context.ticket_dir(self.root, "T-0200")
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
        ticket = progress.collect_ticket(self.root, "T-0200", gate=lambda phase, req, state: [])
        rows = {r["phase"]: r for r in ticket["acceptance_rows"]}
        self.assertEqual(rows[1]["claimed"], "已完成")
        self.assertEqual(rows[1]["evidence"], "仅声明")
        self.assertEqual(rows[3]["actual"], "本次通过")
        self.assertEqual(rows[3]["evidence"], "已验证")
        self.assertEqual(rows[5]["actual"], "未到达")
        self.assertEqual(rows[5]["evidence"], "无")

    def test_overview_lists_evidence_chain(self):
        ev = self.root / "awr-evidence"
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
        snapshot = progress.collect_snapshot(self.root)
        self.assertEqual(snapshot["evidence_files"][0]["key"], "awr001-contract-fingerprint")
        html = render.render_overview(snapshot)
        self.assertIn("证据链", html)
        self.assertIn("本地验证", html)

    def test_issue_detail_renders_fields(self):
        html = render.render_issue(_snapshot(), _ticket(), 0)
        self.assertIsNotNone(html)
        self.assertIn("gate.rule_missing", html)
        self.assertIn("detail", html)
        self.assertIsNone(render.render_issue(_snapshot(), _ticket(), 99))


class LiveServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = _make_project(Path(cls._tmp.name) / "proj")
        cls._ctx = _serving(cls.root)
        cls.base = cls._ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._ctx.__exit__(None, None, None)
        cls._tmp.cleanup()

    def test_live_routes(self):
        status, body = _get(self.base + "/")
        self.assertEqual(status, 200)
        self.assertIn("T-0001", body)

        status, body = _get(self.base + "/ticket/T-0001")
        self.assertEqual(status, 200)
        self.assertIn("订单宽表", body)

        status, body = _get(self.base + "/snapshot.json")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["tickets"][0]["id"], "T-0001")

        status, _ = _get(self.base + "/ticket/T-4040")
        self.assertEqual(status, 404)

    def test_collect_snapshot_is_stable(self):
        """两次快照之间 _state.json 的字节必须一致（只读承诺）。"""
        state_file = self.root / ".data-dev" / "tickets" / "T-0001" / "_state.json"
        before = state_file.read_bytes()
        first = progress.collect_snapshot(self.root)
        second = progress.collect_snapshot(self.root)
        after = state_file.read_bytes()
        self.assertEqual(before, after)
        self.assertEqual(first["tickets"][0]["id"], second["tickets"][0]["id"])

    def test_ticket_page_has_acceptance_table_and_evidence_note(self):
        status, body = _get(self.base + "/ticket/T-0001")
        self.assertEqual(status, 200)
        self.assertIn("验收对照", body)
        self.assertIn("证据链", body)

    def test_issue_detail_page(self):
        """该夹具的工单没有 issue，越界应 404。"""
        status, _ = _get(self.base + "/ticket/T-0001/issue/0")
        self.assertEqual(status, 404)

    def test_server_on_empty_project_returns_200(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fresh"
            root.mkdir()
            with _serving(root) as base:
                status, body = _get(f"{base}/")
                self.assertEqual(status, 200)
                self.assertIn("还没有工单", body)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
