"""进度快照层的单元测试。

六个夹具覆盖：未开始 / 进行中 / 已通过 / 未验证 / 阻塞 / 检查跑不起来。
gate 用注入的假函数，测的是本模块的判定与算分，不是 validators 的规则本身。

用 unittest 而不是 pytest：CI 跑的是 `python -m unittest discover -s tests`，
pytest 风格的测试在 CI 里根本不会被收集（而且 import pytest 会直接让整个 job 失败）。
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from engine.core import context, validators
from engine.ui import progress, render


def make_ticket(root, ticket_id, **state):
    """在临时项目里造一张工单，返回 req_dir。"""
    req = context.ticket_dir(root, ticket_id)
    req.mkdir(parents=True, exist_ok=True)
    payload = {
        "ticket_id": ticket_id,
        "title": state.pop("title", f"工单 {ticket_id}"),
        "current_phase": state.pop("current_phase", 0),
        "completed": state.pop("completed", []),
        "next_action": state.pop("next_action", ""),
        "transition_log": state.pop("transition_log", []),
        "awaiting_confirmation": state.pop("awaiting_confirmation", False),
        "finished": state.pop("finished", False),
    }
    payload.update(state)
    context.write_json(context.state_path(req), payload)
    return req


def gate_clean(phase, req, state):
    return []


def gate_warn(phase, req, state):
    return [
        validators.Issue("sql.compliance.select_star", phase, "WARN", "禁 SELECT *", file="dw.sql"),
        validators.Issue("sql.compliance.schedule", phase, "WARN", "缺 schedule 注解", file="dw.sql"),
    ]


def gate_halted(phase, req, state):
    return [validators.Issue("sds.evidence.conflict", phase, "HALTED", "证据自相矛盾")]


def gate_fail_env(phase, req, state):
    issue = validators.Issue(
        "gate.environment_unavailable", phase, "WARN", "连不上数仓", origin="environment"
    )
    return [issue]


def gate_raises(phase, req, state):
    raise RuntimeError("warehouse unreachable")


def stage_of(ticket, key):
    for stage in ticket["stages"]:
        if stage["key"] == key:
            return stage
    raise AssertionError(f"stage {key} missing")


class ProgressSnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_pending_ticket(self):
        """未开始：只有 P0 在跑。"""
        make_ticket(self.root, "T-0001", current_phase=0)
        snap = progress.collect_snapshot(self.root, gate=gate_clean)
        ticket = snap["tickets"][0]
        self.assertEqual(stage_of(ticket, "P0")["state"], progress.STATE_RUNNING)
        self.assertEqual(stage_of(ticket, "P1")["state"], progress.STATE_PENDING)
        self.assertEqual(ticket["progress_pct"], 2)  # 5 * 0.3 = 1.5 -> 2
        self.assertEqual(ticket["verified_pct"], 0)

    def test_running_current_phase(self):
        """进行中：前两阶段已过关，当前阶段 gate 干净但还没转场。"""
        make_ticket(self.root, "T-0002", current_phase=2, completed=[1])
        ticket = progress.collect_snapshot(self.root, gate=gate_clean)["tickets"][0]
        self.assertEqual(stage_of(ticket, "P0")["state"], progress.STATE_PASSED)
        self.assertEqual(stage_of(ticket, "P1")["state"], progress.STATE_PASSED)
        self.assertEqual(stage_of(ticket, "P2")["state"], progress.STATE_RUNNING)
        self.assertEqual(stage_of(ticket, "P3")["state"], progress.STATE_PENDING)
        self.assertEqual(ticket["progress_pct"], 30)  # 5 + 20 + 15*0.3 = 29.5
        self.assertEqual(ticket["verified_pct"], 25)  # 只算真正过关的 5 + 20

    def test_passed_phases(self):
        """已通过：五个阶段有 completed 记录，当前阶段 gate 干净。"""
        make_ticket(self.root, "T-0003", current_phase=5, completed=[1, 2, 3, 4])
        ticket = progress.collect_snapshot(self.root, gate=gate_clean)["tickets"][0]
        self.assertEqual(stage_of(ticket, "P4")["state"], progress.STATE_PASSED)
        self.assertEqual(stage_of(ticket, "P5")["state"], progress.STATE_RUNNING)
        self.assertEqual(ticket["progress_pct"], 80)  # 5+20+15+20+15+4.5 = 79.5
        self.assertEqual(ticket["verified_pct"], 75)

    def test_unverified_with_warnings(self):
        """未验证：当前阶段 gate 有 WARN 未消解 —— 不能显示成通过。"""
        make_ticket(self.root, "T-0004", current_phase=3, completed=[1, 2])
        ticket = progress.collect_snapshot(self.root, gate=gate_warn)["tickets"][0]
        stage = stage_of(ticket, "P3")
        self.assertEqual(stage["state"], progress.STATE_UNVERIFIED)
        self.assertEqual(stage["issues"]["warn"], 2)
        self.assertEqual(ticket["progress_pct"], 52)  # 40 + 20*0.6
        self.assertEqual(ticket["verified_pct"], 40)

    def test_blocked_by_halted(self):
        """阻塞：HALTED 优先于一切。"""
        make_ticket(self.root, "T-0005", current_phase=3, completed=[1, 2])
        ticket = progress.collect_snapshot(self.root, gate=gate_halted)["tickets"][0]
        self.assertEqual(stage_of(ticket, "P3")["state"], progress.STATE_BLOCKED)
        self.assertEqual(ticket["progress_pct"], 50)  # 40 + 20*0.5
        self.assertIs(progress.needs_attention(ticket), True)

    def test_unverified_when_advanced_without_record(self):
        """转场了但 completed 里没记录：算未验证，不能算通过。"""
        make_ticket(self.root, "T-0006", current_phase=3, completed=[1])
        ticket = progress.collect_snapshot(self.root, gate=gate_clean)["tickets"][0]
        self.assertEqual(stage_of(ticket, "P1")["state"], progress.STATE_PASSED)
        self.assertEqual(stage_of(ticket, "P2")["state"], progress.STATE_UNVERIFIED)
        self.assertEqual(ticket["progress_pct"], 40)  # 5 + 20 + 15*0.6 + 20*0.3 = 40

    def test_gate_crash_is_environment_not_implementation(self):
        """检查跑不起来：记为环境不可用，进「需要我处理」，不当成代码写错。"""
        make_ticket(self.root, "T-0007", current_phase=3, completed=[1, 2])
        ticket = progress.collect_snapshot(self.root, gate=gate_raises)["tickets"][0]
        self.assertEqual(ticket["gate_error"]["origin"], "environment")
        self.assertEqual(ticket["gate_error"]["code"], "gate.environment_unavailable")
        self.assertEqual(stage_of(ticket, "P3")["state"], progress.STATE_UNVERIFIED)
        self.assertIs(progress.needs_attention(ticket), True)

    def test_environment_issues_block_the_stage(self):
        """全是环境类 issue：阶段判阻塞，因为不是实现的问题。"""
        make_ticket(self.root, "T-0008", current_phase=3, completed=[1, 2])
        ticket = progress.collect_snapshot(self.root, gate=gate_fail_env)["tickets"][0]
        self.assertEqual(stage_of(ticket, "P3")["state"], progress.STATE_BLOCKED)
        self.assertIs(progress.needs_attention(ticket), True)

    def test_snapshot_is_read_only(self):
        """硬约束：跑两次快照，_state.json 的 sha256 必须不变。"""
        req = make_ticket(self.root, "T-0009", current_phase=2, completed=[1])
        path = context.state_path(req)
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        progress.collect_snapshot(self.root, gate=gate_warn)
        progress.collect_snapshot(self.root, gate=gate_warn)
        after = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(before, after)

    def test_no_awr_ledger_degrades(self):
        """没有 .awr 台账的项目必须能打开，不报错。"""
        make_ticket(self.root, "T-0010", current_phase=1, completed=[])
        snap = progress.collect_snapshot(self.root, gate=gate_clean)
        self.assertEqual(snap["project"]["awr"], "absent")
        self.assertEqual(
            snap["project"]["evidence"], {"verified": 0, "locally_verified": 0, "reported": 0}
        )
        self.assertEqual(snap["project"]["ticket_count"], 1)

    def test_attention_tickets_sort_first(self):
        """需要处理的工单排前面。"""
        make_ticket(
            self.root,
            "T-0011",
            current_phase=2,
            completed=[1],
            transition_log=[{"at": "2026-11-29T10:00:00Z"}],
        )
        make_ticket(
            self.root,
            "T-0012",
            current_phase=3,
            completed=[1, 2],
            awaiting_confirmation=True,
            transition_log=[{"at": "2026-11-28T10:00:00Z"}],
        )
        snap = progress.collect_snapshot(self.root, gate=gate_clean)
        self.assertEqual(snap["tickets"][0]["id"], "T-0012")
        self.assertEqual(snap["project"]["attention_count"], 1)

    def test_markdown_export(self):
        """Markdown 导出含表头与工单。"""
        make_ticket(self.root, "T-0013", current_phase=2, completed=[1])
        md = progress.format_markdown(progress.collect_snapshot(self.root, gate=gate_clean))
        self.assertIn("| 工单 | 阶段 | 进度 | 已验证 | 下一步 |", md)
        self.assertIn("T-0013", md)

    def test_real_stage_gate_smoke(self):
        """不注入假 gate：真 stage_gate 在空工单上不能把快照打断。"""
        make_ticket(self.root, "T-0014", current_phase=3, completed=[1, 2])
        ticket = progress.collect_ticket(self.root, "T-0014")
        self.assertEqual(ticket["id"], "T-0014")
        self.assertTrue(0 <= ticket["progress_pct"] <= 100)

    def test_only_current_stage_carries_issue_counts(self):
        """检查结果只属于当前阶段，别摊到老阶段和未到达阶段上。"""
        make_ticket(self.root, "T-0100", current_phase=3, completed=[1, 2])
        ticket = progress.collect_ticket(self.root, "T-0100", gate=gate_warn)
        current = stage_of(ticket, "P3")
        self.assertEqual(current["issues"]["warn"], 2)
        for key in ("P0", "P1", "P2", "P4", "P5", "P6"):
            self.assertEqual(stage_of(ticket, key)["issues"], {"halted": 0, "fail": 0, "warn": 0}, key)

    def test_attention_reasons_and_section(self):
        """需要我处理：要给原因，不是只给红框。"""
        make_ticket(self.root, "T-0300", current_phase=3, completed=[1, 2], awaiting_confirmation=True)
        ticket = progress.collect_ticket(self.root, "T-0300", gate=gate_fail_env)
        reasons = progress.attention_reasons(ticket)
        self.assertIn("等你确认", reasons)
        self.assertTrue(any("环境" in r for r in reasons), reasons)

        snapshot = progress.collect_snapshot(self.root)
        self.assertEqual(snapshot["attention"][0]["id"], "T-0300")
        html = render.render_overview(snapshot)
        self.assertIn("需要我处理", html)
        self.assertIn("等你确认", html)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
