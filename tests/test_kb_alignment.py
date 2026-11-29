"""DDP 与知识库插件三处对齐的行为测试（partition 推导 / calibers 拒绝占位 / 新鲜度门）。

对应改动：
  1. ``knowledge_ingest.build_request`` 的 partition 从 DDL 与调度推导，不再硬编码 ds/daily/30
  2. 无字段映射时返回 ``knowledge_calibers_missing``，不把占位文字写进知识库
  3. ``validators._rule9_knowledge_fresh`` 把知识文档的 generated_at 换算成天数，超期告警/拦截
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.core import context, knowledge_ingest, validators


def _write(path: Path, text: str) -> None:
    """用内建 open 而不是 Path.write_text(..., newline=...)——后者是 3.10 才有的参数。"""
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _sds(**overrides):
    data = {
        "knowledge_source_uri": "viking://resources/dw/table/dim_user.md",
    }
    data.update(overrides)
    return data


class FreshnessRuleTests(unittest.TestCase):
    """_rule9_knowledge_fresh 的天数换算与阈值。"""

    LIMITS = {"knowledge_fresh_warn_days": 90, "knowledge_fresh_fail_days": 180}
    NOW = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

    def _issues(self, sds, limits=None):
        issues = []
        validators._rule9_knowledge_fresh(sds, limits or self.LIMITS, issues, now=self.NOW)
        return issues

    def test_no_uri_skips(self):
        self.assertEqual(self._issues({"knowledge_collected_at": "2020-01-01"}), [])

    def test_missing_collected_at_warns(self):
        issues = self._issues(_sds())
        self.assertEqual([i.code for i in issues], ["sds.traceability.fresh.unknown"])
        self.assertEqual(issues[0].severity, "WARN")

    def test_unparseable_collected_at_warns(self):
        issues = self._issues(_sds(knowledge_collected_at="上周"))
        self.assertEqual([i.code for i in issues], ["sds.traceability.fresh.unknown"])

    def test_fresh_knowledge_passes(self):
        recent = (self.NOW - timedelta(days=7)).isoformat()
        self.assertEqual(self._issues(_sds(knowledge_collected_at=recent)), [])

    def test_between_thresholds_warns(self):
        stale = (self.NOW - timedelta(days=120)).isoformat()
        issues = self._issues(_sds(knowledge_collected_at=stale))
        self.assertEqual([i.code for i in issues], ["sds.traceability.fresh"])
        self.assertEqual(issues[0].severity, "WARN")
        self.assertIn("120.0", issues[0].message)

    def test_over_fail_threshold_fails(self):
        ancient = (self.NOW - timedelta(days=400)).isoformat()
        issues = self._issues(_sds(knowledge_collected_at=ancient))
        self.assertEqual([i.code for i in issues], ["sds.traceability.fresh"])
        self.assertEqual(issues[0].severity, "FAIL")

    def test_thresholds_come_from_limits(self):
        fifteen = (self.NOW - timedelta(days=15)).isoformat()
        strict = {"knowledge_fresh_warn_days": 10, "knowledge_fresh_fail_days": 20}
        issues = self._issues(_sds(knowledge_collected_at=fifteen), limits=strict)
        self.assertEqual([i.code for i in issues], ["sds.traceability.fresh"])

    def test_naive_datetime_treated_as_utc(self):
        naive = (self.NOW - timedelta(days=200)).replace(tzinfo=None).isoformat()
        issues = self._issues(_sds(knowledge_collected_at=naive))
        self.assertEqual(issues[0].severity, "FAIL")

    def test_future_timestamp_clamped(self):
        future = (self.NOW + timedelta(days=30)).isoformat()
        self.assertEqual(self._issues(_sds(knowledge_collected_at=future)), [])

    def test_z_suffix_is_accepted(self):
        recent = (self.NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(self._issues(_sds(knowledge_collected_at=recent)), [])


class PartitionHelperTests(unittest.TestCase):
    """DDL / crontab / 架构文档 三处推导。"""

    def test_partition_column_from_ddl(self):
        ddl = "CREATE TABLE t (id STRING) PARTITIONED BY (ds STRING);"
        self.assertEqual(knowledge_ingest._partition_column(ddl), "ds")

    def test_partition_column_takes_first_of_many(self):
        ddl = "CREATE TABLE t (id STRING)\nPARTITIONED BY (dt STRING, hour STRING)"
        self.assertEqual(knowledge_ingest._partition_column(ddl), "dt")

    def test_partition_column_absent(self):
        self.assertEqual(knowledge_ingest._partition_column("ALTER TABLE t ADD COLUMN a STRING;"), "")

    def test_partition_column_rejects_unsafe_ident(self):
        ddl = "CREATE TABLE t (id STRING) PARTITIONED BY (`ds` STRING)"
        self.assertEqual(knowledge_ingest._partition_column(ddl), "")

    def test_daily_cron(self):
        self.assertEqual(knowledge_ingest._partition_type("0 2 * * *"), "daily")

    def test_hourly_cron(self):
        self.assertEqual(knowledge_ingest._partition_type("0 * * * *"), "hourly")

    def test_cron_minute_not_zero_has_no_type(self):
        self.assertEqual(knowledge_ingest._partition_type("*/30 * * * *"), "")

    def test_missing_cron_has_no_type(self):
        self.assertEqual(knowledge_ingest._partition_type(""), "")

    def test_retention_from_text(self):
        self.assertEqual(knowledge_ingest._retention_days("分区保留 90 天"), 90)

    def test_retention_zero_is_rejected(self):
        self.assertIsNone(knowledge_ingest._retention_days("保留 0 天"))

    def test_retention_absent(self):
        self.assertIsNone(knowledge_ingest._retention_days("没有写保留期"))


class BuildRequestTests(unittest.TestCase):
    """用种子工单真实跑 build_request。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ddp-kb-align-")
        root = Path(cls.tmp)
        from engine import ddp as ddp_module  # noqa: F401  触发 CLI 注册

        rc = context.ensure_project(root) if hasattr(context, "ensure_project") else None
        del rc
        cls.root = root

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="case-", dir=self.tmp))
        self.addCleanup(shutil.rmtree, self.work, True)

    def _seed(self):
        """造一个已完成工单的副本，产物齐全（用 demo 生成）。"""
        seed = Path(tempfile.mkdtemp(prefix="seed-", dir=self.tmp))
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "-m", "engine.ddp", "--root", str(seed), "demo", "--autopilot"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        tickets = seed / ".data-dev" / "tickets"
        ticket = sorted(p.name for p in tickets.iterdir())[0]
        return seed, ticket

    def _copy(self, path: Path) -> Path:
        dest = self.work / path.name
        shutil.copytree(path, dest)
        return dest

    def test_seed_request_has_no_invented_partition(self):
        seed, ticket = self._seed()
        built = knowledge_ingest.build_request(seed, ticket)
        self.assertTrue(built.get("ok"), built)
        request = built["request"]
        # 种子工单的 DDL 是 ALTER，没有 PARTITIONED BY，所以不能凭空虚造分区
        self.assertEqual(request["partition"], {})
        self.assertTrue(request["calibers"])
        self.assertNotIn("本次任务未声明字段映射。", request["calibers"])

    def test_missing_mappings_refuses_to_write(self):
        seed, ticket = self._seed()
        sds_path = seed / ".data-dev" / "tickets" / ticket / "sds_design.json"
        sds = json.loads(sds_path.read_text(encoding="utf-8"))
        sds["field_mappings"] = []
        # 连知识源也去掉：只要还剩一个来源，calibers 就非空（那是真实信息，不是占位）
        sds.pop("knowledge_source_uri", None)
        _write(sds_path, json.dumps(sds, ensure_ascii=False))
        payload = knowledge_ingest.build_request(seed, ticket)
        self.assertFalse(payload.get("ok"), payload)
        self.assertEqual(payload["gate"], "knowledge_calibers_missing")

    def test_partition_and_retention_are_derived(self):
        seed, ticket = self._seed()
        req = seed / ".data-dev" / "tickets" / ticket
        ddl = req / "ddl" / f"{ticket.lower()}.sql"
        if not ddl.is_file():
            ddl = next((req / "ddl").glob("*.sql"))
        _write(
            ddl,
            "CREATE TABLE ads_user_act_di (\n  id STRING\n) PARTITIONED BY (ds STRING);\n",
        )
        _write(req / "architecture_doc.md", "# 架构\n\n分区保留 180 天。\n")
        built = knowledge_ingest.build_request(seed, ticket)
        self.assertTrue(built.get("ok"), built)
        partition = built["request"]["partition"]
        self.assertEqual(partition["partition_column"], "ds")
        self.assertEqual(partition["type"], "daily")
        self.assertEqual(partition["retention_days"], 180)


if __name__ == "__main__":
    unittest.main()
