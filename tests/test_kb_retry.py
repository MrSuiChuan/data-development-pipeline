"""知识回写失败可重试的行为测试。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from engine.core import context, knowledge_ingest


FAKE_ENGINE = '''"""假的知识库引擎：按控制文件决定成功还是失败，并把收到的请求留一份。"""
import json
import sys
from pathlib import Path

args = sys.argv[1:]
request_path = Path(args[args.index("--request") + 1])
root = Path(__file__).resolve().parents[1]
payload = json.loads(request_path.read_text(encoding="utf-8"))
(root / "seen.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
if (root / "fail.flag").is_file():
    print(json.dumps({"ok": False, "gate": "auto_ingest_publish", "reason": "模拟发布失败"}))
    sys.exit(1)
print(json.dumps({"ok": True, "version": "v-test", "uri": "viking://resources/demo-table.md"}))
'''


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ddp-kb-retry-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "proj"
        proc = subprocess.run(
            [sys.executable, "-m", "engine.ddp", "--root", str(self.root), "demo", "--autopilot"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        tickets = self.root / ".data-dev" / "tickets"
        self.ticket = sorted(p.name for p in tickets.iterdir())[0]

        self.kbp = self.tmp / "kbp"
        (self.kbp / "engine").mkdir(parents=True)
        (self.kbp / "engine" / "kbp.py").write_text(FAKE_ENGINE, encoding="utf-8")

        config = context.load_config(self.root)
        config.setdefault("knowledge", {})["auto_update"] = {
            "enabled": True,
            "kbp_root": str(self.kbp),
            "kbp_engine": str(self.kbp / "engine" / "kbp.py"),
            "timeout_s": 60,
        }
        context.write_json(context.config_path(self.root), config)
        # demo 的 finish 已经在无 KB 配置的情况下试过一次，会留下一条 knowledge_kb_missing；
        # 每个用例都从这里重新开始，计数才可预测。
        knowledge_ingest.retry_state_path(self._req()).unlink(missing_ok=True)

    # -- 工具 -------------------------------------------------------------
    def _req(self) -> Path:
        return context.ticket_dir(self.root, self.ticket)

    def _fail(self) -> None:
        (self.kbp / "fail.flag").write_text("1", encoding="utf-8")

    def _heal(self) -> None:
        flag = self.kbp / "fail.flag"
        if flag.is_file():
            flag.unlink()

    def _state(self):
        return knowledge_ingest.load_retry_state(self._req())

    # -- 用例 -------------------------------------------------------------
    def test_failure_is_recorded_with_attempts(self):
        self._fail()
        result = knowledge_ingest.submit(self.root, self.ticket)
        self.assertFalse(result["ok"])
        state = self._state()
        self.assertEqual(state["attempts"], 1)
        self.assertTrue(state["retryable"])
        self.assertEqual(state["gate"], "auto_ingest_publish")
        self.assertTrue(Path(state["request"]).is_file())
        self.assertEqual(len(state["history"]), 1)

    def test_repeated_failures_increment_attempts(self):
        self._fail()
        knowledge_ingest.submit(self.root, self.ticket)
        knowledge_ingest.submit(self.root, self.ticket)
        state = self._state()
        self.assertEqual(state["attempts"], 2)
        self.assertEqual(len(state["history"]), 2)

    def test_history_is_capped(self):
        self._fail()
        for _ in range(8):
            knowledge_ingest.submit(self.root, self.ticket)
        state = self._state()
        self.assertEqual(state["attempts"], 8)
        self.assertEqual(len(state["history"]), 5)

    def test_permanent_gate_is_not_retryable(self):
        before = context.load_config(self.root)
        before["knowledge"]["auto_update"]["kbp_engine"] = str(self.tmp / "nope.py")
        context.write_json(context.config_path(self.root), before)
        result = knowledge_ingest.submit(self.root, self.ticket)
        self.assertEqual(result["gate"], "knowledge_kb_missing")
        state = self._state()
        self.assertFalse(state["retryable"])
        refused = knowledge_ingest.retry(self.root, self.ticket)
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["gate"], "knowledge_retry_not_retryable")

    def test_success_clears_the_record(self):
        self._fail()
        knowledge_ingest.submit(self.root, self.ticket)
        self.assertTrue(knowledge_ingest.retry_state_path(self._req()).is_file())
        self._heal()
        result = knowledge_ingest.retry(self.root, self.ticket)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["retried_from_attempt"], 1)
        self.assertFalse(knowledge_ingest.retry_state_path(self._req()).is_file())

    def test_retry_reuses_the_original_request(self):
        self._fail()
        knowledge_ingest.submit(self.root, self.ticket)
        first_seen = json.loads((self.kbp / "seen.json").read_text(encoding="utf-8"))

        # 改掉 SDS：如果 retry 重新 build 请求，看到的内容就会变
        sds_path = self._req() / "sds_design.json"
        sds = json.loads(sds_path.read_text(encoding="utf-8"))
        sds["target_table"]["comment"] = "被改过的注释"
        sds_path.write_text(json.dumps(sds, ensure_ascii=False), encoding="utf-8")

        self._heal()
        result = knowledge_ingest.retry(self.root, self.ticket)
        self.assertTrue(result["ok"], result)
        second_seen = json.loads((self.kbp / "seen.json").read_text(encoding="utf-8"))
        self.assertEqual(
            first_seen["basic_info"]["comment"],
            second_seen["basic_info"]["comment"],
            "retry 必须复用失败时落盘的请求，不能重新生成",
        )

    def test_missing_record_is_reported(self):
        result = knowledge_ingest.retry(self.root, self.ticket)
        self.assertFalse(result["ok"])
        self.assertEqual(result["gate"], "knowledge_retry_missing")

    def test_retry_failure_keeps_record_and_bumps_attempts(self):
        self._fail()
        knowledge_ingest.submit(self.root, self.ticket)
        again = knowledge_ingest.retry(self.root, self.ticket)
        self.assertFalse(again["ok"])
        self.assertEqual(again["retry_of_attempt"], 1)
        self.assertEqual(self._state()["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
