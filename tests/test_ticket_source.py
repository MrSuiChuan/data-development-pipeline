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


if __name__ == "__main__":
    unittest.main()
