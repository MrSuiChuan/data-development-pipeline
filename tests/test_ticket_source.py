"""状态真相迁向源文件：源权威、投影可重建。

这里固定 0.1.0 的四条语义：
  1. 写工单状态会同时产出源文件与投影，两者内容一致
  2. 只改投影不会被引擎采信（读的是源）
  3. 按源重建投影会把手改的投影覆盖回去
  4. 源缺失时明确报 `ticket_source_missing`，不静默降级
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "engine" / "ddp.py"
TICKET = "T-0001"
SOURCE_REL = Path("tickets") / TICKET / "ticket-state.json"
PROJECTION_REL = Path(".data-dev") / "tickets" / TICKET / "_state.json"


def run_engine(root: Path, *args: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(ENGINE), "--root", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc


class TicketSourceCase(unittest.TestCase):
    """每个用例一份 demo 种子副本。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._seed = tempfile.TemporaryDirectory()
        cls.seed = Path(cls._seed.name) / "seed"
        proc = subprocess.run(
            [sys.executable, str(ENGINE), "--root", str(cls.seed), "demo", "--autopilot"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise unittest.SkipTest(f"种子生成失败：{proc.stdout}{proc.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._seed.cleanup()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        shutil.copytree(self.seed, self.root)

    # --- 工具 -----------------------------------------------------------
    def source_path(self) -> Path:
        return self.root / SOURCE_REL

    def projection_path(self) -> Path:
        return self.root / PROJECTION_REL

    def read_source(self) -> dict:
        return json.loads(self.source_path().read_text(encoding="utf-8"))

    def read_projection(self) -> dict:
        return json.loads(self.projection_path().read_text(encoding="utf-8"))

    def write_projection(self, data: dict) -> None:
        self.projection_path().write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


class SourceOfTruthTests(TicketSourceCase):
    def test_seed_writes_both_source_and_projection(self) -> None:
        self.assertTrue(self.source_path().is_file(), "种子应当已经产出源文件")
        self.assertTrue(self.projection_path().is_file(), "投影也应当存在")
        self.assertEqual(self.read_source(), self.read_projection())

    def test_source_is_git_visible_while_projection_is_ignored(self) -> None:
        ignore = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        entries = {line.strip() for line in ignore}
        self.assertIn(".data-dev/", entries, "投影必须在 .gitignore 里")
        self.assertNotIn("tickets/", entries, "源文件所在目录不能被忽略")

    def test_hand_edited_projection_is_ignored_on_read(self) -> None:
        touched = self.read_projection()
        touched["current_phase"] = 99
        touched["title"] = "被人手改过的投影"
        self.write_projection(touched)

        proc = run_engine(self.root, "ticket", "show", "--ticket", TICKET)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        shown = json.loads(proc.stdout)
        self.assertNotEqual(shown.get("current_phase"), 99, "读状态应当以源为准")
        self.assertNotEqual(shown.get("title"), "被人手改过的投影")

    def test_sync_restores_projection_from_source(self) -> None:
        touched = self.read_projection()
        touched["current_phase"] = 99
        self.write_projection(touched)

        proc = run_engine(self.root, "ticket", "sync", "--ticket", TICKET)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.read_projection(), self.read_source())

    def test_verify_reports_out_of_sync(self) -> None:
        clean = run_engine(self.root, "ticket", "verify-source", "--ticket", TICKET)
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        self.assertTrue(json.loads(clean.stdout)["results"][0]["in_sync"])

        touched = self.read_projection()
        touched["current_phase"] = 99
        self.write_projection(touched)

        dirty = run_engine(self.root, "ticket", "verify-source", "--ticket", TICKET)
        self.assertEqual(dirty.returncode, 0, dirty.stdout + dirty.stderr)
        payload = json.loads(dirty.stdout)["results"][0]
        self.assertFalse(payload["in_sync"])
        self.assertIn("current_phase", [d["field"] for d in payload["diffs"]])

    def test_missing_source_is_reported_not_silently_ignored(self) -> None:
        self.source_path().unlink()
        proc = run_engine(self.root, "ticket", "sync", "--ticket", TICKET)
        self.assertNotEqual(proc.returncode, 0, "源缺失时 sync 必须失败")
        self.assertIn("ticket_source_missing", proc.stdout + proc.stderr)


class MigrationTests(TicketSourceCase):
    def test_migrate_creates_source_from_projection(self) -> None:
        self.source_path().unlink()
        self.assertTrue(self.projection_path().is_file())

        proc = run_engine(self.root, "ticket", "migrate", "--ticket", TICKET)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(self.source_path().is_file())
        self.assertEqual(self.read_source(), self.read_projection())

    def test_migrate_refuses_to_overwrite_without_flag(self) -> None:
        proc = run_engine(self.root, "ticket", "migrate", "--ticket", TICKET)
        self.assertNotEqual(proc.returncode, 0, "源已存在时不该静默覆盖")
        self.assertIn("ticket_source_exists", proc.stdout + proc.stderr)

    def test_migrate_overwrite_takes_projection_values(self) -> None:
        touched = self.read_projection()
        touched["title"] = "来自旧投影的标题"
        self.write_projection(touched)

        proc = run_engine(self.root, "ticket", "migrate", "--ticket", TICKET, "--overwrite")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.read_source()["title"], "来自旧投影的标题")


class PublishSurfaceTests(TicketSourceCase):
    """源文件属于发布面：进版本库、会被推到公开仓库，所以写入口就脱敏。

    工单的描述、备注、下一步都是自由文本，粘贴一句带用户名的绝对路径就漏一次环境指纹。
    这里固定三条：写的时候脱掉、历史文件查得出来、查出来后能洗干净且源与投影仍一致。
    """

    # 探针串在运行时拼，不写字面量：这个文件本身也在发布面上
    WIN = "C:" + chr(92) + "Users" + chr(92) + "someone" + chr(92) + "orders.csv"
    LAN = ".".join(["10", "1", "2", "3"])

    def plant(self, field: str, value: str) -> None:
        data = self.read_source()
        data[field] = value
        self.source_path().write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def test_write_redacts_local_path_and_private_ip(self) -> None:
        self.plant("description_md", f"描述里粘了 {self.WIN}\n顺手写了 {self.LAN}")

        proc = run_engine(self.root, "ticket", "redact", "--ticket", TICKET)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        cleaned = self.source_path().read_text(encoding="utf-8")
        self.assertNotIn("someone", cleaned)
        self.assertNotIn(self.LAN, cleaned)
        self.assertIn("~", cleaned)
        self.assertIn("<LAN-IP>", cleaned)

        audit = run_engine(self.root, "ticket", "audit", "--ticket", TICKET)
        self.assertEqual(audit.returncode, 0, audit.stdout + audit.stderr)
        self.assertTrue(json.loads(audit.stdout)["ok"])

    def test_audit_flags_a_planted_fingerprint(self) -> None:
        self.plant("next_action", f"去 {self.WIN} 看")

        proc = run_engine(self.root, "ticket", "audit", "--ticket", TICKET)
        self.assertNotEqual(proc.returncode, 0, "有指纹时 audit 必须非 0 退出")
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["findings"])
        self.assertEqual(payload["findings"][0]["placeholder"], "~")

    def test_redaction_keeps_source_and_projection_identical(self) -> None:
        # 脱敏必须发生在写源之前/同时，否则源洗净了、投影还是脏的，verify-source 会报 diff
        self.plant("next_action", f"去 {self.WIN} 看")

        proc = run_engine(self.root, "ticket", "redact", "--ticket", TICKET)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        verify = run_engine(self.root, "ticket", "verify-source", "--ticket", TICKET)
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        self.assertTrue(json.loads(verify.stdout)["results"][0]["in_sync"])
        self.assertNotIn("someone", self.projection_path().read_text(encoding="utf-8"))

    def test_engine_write_path_redacts_before_dumping(self) -> None:
        # 引擎自己写状态时（save）也要脱敏：直接调 ticket_source.save
        sys.path.insert(0, str(REPO / "engine"))
        self.addCleanup(sys.path.remove, str(REPO / "engine"))
        from core import ticket_source  # noqa: PLC0415 - 引擎包不在仓库根，按需挂路径

        state = self.read_source()
        state["title"] = f"标题里有 {self.WIN}"
        result = ticket_source.save(self.root, TICKET, state)
        self.assertTrue(result.get("redacted"), "save 应当报告脱敏命中")
        self.assertNotIn("someone", self.source_path().read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
