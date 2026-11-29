"""全生命周期测试：P0 提交 → P1 SDS → 准入 → P2 架构 → P3 研发 → P4 测试 → P5 部署 → P6 语义 → finish。

每个阶段都有正例（应通过）与反例（应被拦下，且断言到**具体规则码**）。

反例的做法：先跑一次 `demo --autopilot` 造出一个能跑到 finish 的完整项目当种子，
每个反例只在这份种子副本上做**单点改动**，因此命中的码可以预期、不会互相污染。

CI 跑的是 `python -m unittest discover -s tests`，所以这里全部用 unittest，不用 pytest。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_REPO = Path(__file__).resolve().parent.parent
ENGINE = ROOT_REPO / "engine"
sys.path.insert(0, str(ENGINE))

from core import validators as V  # noqa: E402

TICKET = "T-0001"
BLOCKING = ("FAIL", "HALTED")


def run_engine(root: Path, *argv: str) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(ENGINE / "ddp.py"), "--root", str(root), *argv]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


class _Seed:
    """类级种子项目：`demo --autopilot` 只跑一次。"""

    _holder: tempfile.TemporaryDirectory | None = None
    _root: Path | None = None

    @classmethod
    def root(cls) -> Path:
        if cls._root is None and cls._holder is None:
            cls._holder = tempfile.TemporaryDirectory()
            root = Path(cls._holder.name) / "seed"
            proc = run_engine(root, "demo", "--autopilot")
            if proc.returncode != 0:
                raise RuntimeError("种子项目构建失败：\n" + proc.stdout + "\n" + proc.stderr)
            cls._root = root
        assert cls._root is not None
        return cls._root

    @classmethod
    def drop(cls) -> None:
        if cls._holder is not None:
            cls._holder.cleanup()
        cls._holder = None
        cls._root = None


def tearDownModule() -> None:
    _Seed.drop()


class LifecycleCase(unittest.TestCase):
    """每个用例拿到一份独立的种子项目副本。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        shutil.copytree(_Seed.root(), self.root)
        self.req = self.root / ".data-dev" / "tickets" / TICKET
        self.state_path = self.req / "_state.json"
        self.state = json.loads(self.state_path.read_text(encoding="utf-8"))

    # --- 工具 -----------------------------------------------------------
    def save_state(self) -> None:
        """把夹具改过的状态写回**源文件**，并同步投影。

        状态真相是 ``tickets/<id>/ticket-state.json``；只改 ``_state.json`` 会被
        引擎无视（这正是 0.1.0 的语义：投影可重建、不可手改）。
        """
        text = json.dumps(self.state, ensure_ascii=False, indent=2)
        source = self.root / "tickets" / TICKET / "ticket-state.json"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(text, encoding="utf-8")
        self.state_path.write_text(text, encoding="utf-8")

    def write(self, rel: str, text: str) -> None:
        path = self.req / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def read(self, rel: str) -> str:
        return (self.req / rel).read_text(encoding="utf-8")

    def load_json(self, rel: str) -> dict:
        return json.loads(self.read(rel))

    def save_json(self, rel: str, data: object) -> None:
        self.write(rel, json.dumps(data, ensure_ascii=False, indent=2))

    def codes(self, phase: int) -> list[str]:
        issues = V.stage_gate(phase, self.req, self.state)
        return sorted({i.code for i in issues if i.severity in BLOCKING})

    def assertGate(self, phase: int, expected: str) -> None:
        issues = V.stage_gate(phase, self.req, self.state)
        hits = [i for i in issues if i.code == expected and i.severity in BLOCKING]
        self.assertTrue(hits, f"P{phase} 期望命中 {expected}，实际阻塞项={self.codes(phase)}")
        self.assertTrue(hits[0].message.strip(), f"{expected} 的 message 不该为空")

    def assertClean(self, phase: int) -> None:
        self.assertEqual(self.codes(phase), [], f"P{phase} 不该有阻塞项")


# ---------------------------------------------------------------------------
# P0 提交质量门
# ---------------------------------------------------------------------------
class SubmitQualityGateTests(unittest.TestCase):
    def _codes(self, title: str, desc: str) -> list[str]:
        return sorted({i.code for i in V.validate_submit_quality(title, desc)})

    GOOD_TITLE = "【数据需求】用户活跃指标改造"
    GOOD_DESC = (
        "## 背景\n用户域活跃口径重复加工，报表不一致。\n\n"
        "## 目标\n统一产出一张活跃日快照表，补齐机器测试证据与部署门。\n\n"
        "## 范围\n目标表: ads_user_act_di\n来源: dwd_user_di\n\n"
        "## 验收口径\n验收: join_match_rate>=0.995，null_rate=0；P4 报告标 query_id。\n\n"
        "## 风险\n风险: 影响下游 3 张报表，需 code_diff 与发布确认。\n\n"
        "负责人: 张三（业务）/ 李四（数仓）\n计划日期: 2026-09-30\n"
    )

    def test_good_submission_has_no_blocker(self) -> None:
        self.assertEqual(self._codes(self.GOOD_TITLE, self.GOOD_DESC), [])

    def test_title_must_start_with_topic(self) -> None:
        self.assertIn("submit.title.topic", self._codes("用户活跃指标改造", self.GOOD_DESC))

    def test_missing_section(self) -> None:
        desc = self.GOOD_DESC.replace("## 风险\n风险: 影响下游 3 张报表，需 code_diff 与发布确认。\n\n", "")
        self.assertIn("submit.desc.sections", self._codes(self.GOOD_TITLE, desc))

    def test_missing_owner(self) -> None:
        desc = self.GOOD_DESC.replace("负责人: 张三（业务）/ 李四（数仓）\n", "")
        self.assertIn("submit.desc.owner", self._codes(self.GOOD_TITLE, desc))

    def test_missing_plan_date(self) -> None:
        desc = self.GOOD_DESC.replace("计划日期: 2026-09-30\n", "")
        self.assertIn("submit.desc.plan_date", self._codes(self.GOOD_TITLE, desc))

    def test_too_short(self) -> None:
        self.assertIn("submit.desc.too_short", self._codes("【数据需求】短", "太短"))


# ---------------------------------------------------------------------------
# P1 概要设计（SDS 八条硬规则 + 确认门）
# ---------------------------------------------------------------------------
class SdsGateTests(LifecycleCase):
    def test_seed_passes(self) -> None:
        self.assertClean(1)

    def test_missing_file(self) -> None:
        (self.req / "sds_design.json").unlink()
        self.assertGate(1, "sds.file.missing")

    def test_confirm_pending(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["confirmed"] = False
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.confirm.pending")

    def test_rule1_missing_target(self) -> None:
        sds = self.load_json("sds_design.json")
        sds.pop("target_table", None)
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.structure.target")

    def test_rule1_target_missing_keys(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["target_table"] = {"name": "ads_user_act_di"}
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.structure.target_keys")

    def test_rule1_empty_mappings(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["field_mappings"] = []
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.structure.mappings")

    def test_rule1_intermediate_must_be_bool(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["needs_intermediate_table"] = "no"
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.structure.intermediate_bool")

    def test_rule2_inaccurate_needs_correction(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["field_mappings"][0].update({"conclusion": "inaccurate", "correction": ""})
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.conclusion.no_correction")

    def test_rule3_traceability_prefix(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["knowledge_source_uri"] = "http://example.com/no-prefix"
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.traceability.scope")

    def test_rule5_sql_count_threshold(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["sql_validation"]["sql_count"] = 0
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.evidence.sql_count")

    def test_rule6_evidence_mismatch(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["sql_validation"]["join_match_rate"] = 0.5
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.evidence.compare.mismatch")

    def test_rule7_knowledge_gap_needs_traces(self) -> None:
        sds = self.load_json("sds_design.json")
        sds["knowledge_gaps"] = ["口径来源不明", "上游表无说明", "字段含义缺失"]
        self.save_json("sds_design.json", sds)
        self.assertGate(1, "sds.knowledge_gap.traces")


# ---------------------------------------------------------------------------
# P2 架构设计
# ---------------------------------------------------------------------------
class ArchitectureGateTests(LifecycleCase):
    def test_seed_passes(self) -> None:
        self.assertClean(2)

    def test_missing_requirement_spec(self) -> None:
        (self.req / "requirement_spec.md").unlink()
        self.assertGate(2, "arch.spec.missing")

    def test_empty_architecture_doc(self) -> None:
        self.write("architecture_doc.md", "")
        self.assertGate(2, "arch.doc.missing")

    def test_missing_level_marker(self) -> None:
        self.write("architecture_doc.md", "# doc\n\n难度未标注\n\n```json\n{\"tables\": [{\"name\": \"ads_user_act_di\"}]}\n```\n")
        self.assertGate(2, "arch.level.missing")

    def test_level_mismatch(self) -> None:
        doc = self.read("architecture_doc.md").replace("难度级别: L1", "难度级别: L3")
        self.write("architecture_doc.md", doc)
        codes = self.codes(2)
        self.assertIn("arch.level.mismatch", codes)

    def test_missing_tables_block(self) -> None:
        self.write("architecture_doc.md", "# doc\n\n难度级别: L1\n目标表: ads_user_act_di\n\n没有机读块。\n")
        self.assertGate(2, "arch.tables.missing")

    def test_placeholder_left_over(self) -> None:
        self.write(
            "architecture_doc.md",
            "# doc\n\n难度级别: L1\nTODO 补链路\n\n```json\n{\"tables\": [{\"name\": \"ads_user_act_di\"}]}\n```\n",
        )
        self.assertGate(2, "arch.placeholder")

    def test_l2_requires_pipeline_html(self) -> None:
        # L2 才要求 pipeline.html：把状态机与文档同时升到 L2，再删 html
        self.state["level"] = "L2"
        self.save_state()
        doc = self.read("architecture_doc.md").replace("难度级别: L1", "难度级别: L2")
        self.write("architecture_doc.md", doc)
        (self.req / "pipeline.html").unlink()
        self.assertGate(2, "arch.html.missing")

    def test_l2_requires_link_diagram(self) -> None:
        self.state["level"] = "L2"
        self.save_state()
        doc = self.read("architecture_doc.md").replace("难度级别: L1", "难度级别: L2")
        doc = doc.replace("```mermaid\n", "```text\n")  # 去掉 mermaid，也不留图片
        self.write("architecture_doc.md", doc)
        self.assertGate(2, "arch.link.missing")


# ---------------------------------------------------------------------------
# P3 数据研发（目录一致性 + 架构契约 + 机器证据）
# ---------------------------------------------------------------------------
class DataDevGateTests(LifecycleCase):
    def test_seed_passes(self) -> None:
        self.assertClean(3)

    def test_empty_etl_dir(self) -> None:
        (self.req / "etl" / "ads_user_act_di.sql").unlink()
        self.assertGate(3, "dev.empty_dir")

    def test_naming_inconsistent(self) -> None:
        (self.req / "etl" / "ads_user_act_di.sql").rename(self.req / "etl" / "other_name.sql")
        self.assertGate(3, "dev.naming_inconsistent")

    def test_built_table_not_declared(self) -> None:
        body = self.read("ddl/ads_user_act_di.sql").replace("ads_user_act_di", "extra_tbl")
        self.write("ddl/extra_tbl.sql", body)
        self.write("etl/extra_tbl.sql", "SELECT 1;\n")
        self.write("dp_task/extra_tbl.sql", "SELECT 1;\n")
        self.assertGate(3, "dev.arch.table_extra")

    def test_declared_table_not_built(self) -> None:
        doc = self.read("architecture_doc.md")
        start = doc.index("```json")
        end = doc.index("```", start + 7) + 3
        block = '```json\n{\n  "tables": [\n    {"name": "ads_user_act_di"},\n    {"name": "never_built_tbl"}\n  ]\n}\n```'
        self.write("architecture_doc.md", doc[:start] + block + doc[end:])
        self.assertGate(3, "dev.arch.table_missing")

    def test_self_check_pending(self) -> None:
        self.state.get("context", {}).pop("self_check_result", None)
        self.save_state()
        self.assertGate(3, "dev.self_check.pending")

    def test_verify_pending(self) -> None:
        self.state.get("context", {}).pop("verify_result", None)
        self.save_state()
        self.assertGate(3, "dev.verify.pending")

    def test_dev_exec_evidence_missing(self) -> None:
        (self.req / "etl_dev_exec.json").unlink()
        self.assertGate(3, "dev.exec_evidence.missing")


# ---------------------------------------------------------------------------
# P3 的 9 条零容忍 SQL 规则（走 CLI，端到端）
# ---------------------------------------------------------------------------
class SqlZeroToleranceTests(unittest.TestCase):
    """9 条零容忍规则。

    必须用 --file 而不是 --text：没有文件名时校验器会把 SQL 当成只读查询，
    rule 1 走 sql.compliance.readonly 的 WARN 分支，写语句的规则根本不会被评估。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _check(self, sql: str, filename: str = "ads_x.sql", task: bool = False) -> tuple[bool, set[str]]:
        path = self.root / filename
        path.write_text(sql, encoding="utf-8")
        argv = ["sql", "check", "--file", str(path)]
        if task:
            argv.append("--task")
        proc = run_engine(self.root, *argv)
        payload = json.loads(proc.stdout)
        return payload["ok"], {i["code"] for i in payload["issues"]}

    def test_good_sql_passes(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\n-- schedule: 0 2 * * *\n-- source: db.dwd_y\n"
            "INSERT INTO db.ads_x SELECT a, b FROM db.dwd_y WHERE ds = '2026-01-01';\n",
            task=True,
        )
        self.assertTrue(ok, codes)

    def test_rule1_no_target(self) -> None:
        ok, codes = self._check("MERGE INTO t USING s ON (a = b);\n")
        self.assertFalse(ok)
        self.assertIn("sql.compliance.target", codes)

    def test_rule1_name_mismatch(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_other\nINSERT INTO db.ads_other SELECT a FROM db.dwd_y WHERE ds = '2026-01-01';\n",
            filename="ads_x.sql",
        )
        self.assertFalse(ok)
        self.assertIn("sql.compliance.name_mismatch", codes)

    def test_rule2_alter_in_task(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\n-- schedule: 0 2 * * *\nALTER TABLE db.ads_x ADD COLUMNS (c int);\n", task=True
        )
        self.assertFalse(ok)
        self.assertIn("sql.compliance.alter_in_task", codes)

    def test_rule3_update_without_where(self) -> None:
        ok, codes = self._check("-- table: db.ads_x\nUPDATE db.ads_x SET c = 1;\n")
        self.assertFalse(ok)
        self.assertIn("sql.compliance.full_scan_write", codes)

    def test_rule4_prod_hardcode(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\nINSERT INTO db.ads_x SELECT a FROM prod.dwd_y WHERE ds = '2026-01-01';\n"
        )
        self.assertFalse(ok)
        self.assertIn("sql.compliance.prod_hardcode", codes)

    def test_rule5_unbalanced_paren(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\nINSERT INTO db.ads_x SELECT ((a FROM db.dwd_y WHERE ds = '2026-01-01';\n"
        )
        self.assertFalse(ok)
        self.assertIn("sql.compliance.unbalanced", codes)

    def test_rule5_unbalanced_quote(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\nINSERT INTO db.ads_x SELECT a FROM db.dwd_y WHERE ds = '2026-01-01;\n"
        )
        self.assertFalse(ok)
        self.assertIn("sql.compliance.unbalanced_quote", codes)

    def test_rule7_select_star(self) -> None:
        ok, codes = self._check("-- table: db.ads_x\nINSERT INTO db.ads_x SELECT * FROM db.dwd_y WHERE ds = '2026-01-01';\n")
        self.assertFalse(ok)
        self.assertIn("sql.compliance.select_star", codes)

    def test_rule8_dp_task_requires_schedule(self) -> None:
        ok, codes = self._check("-- table: db.ads_x\nINSERT INTO db.ads_x SELECT a FROM db.dwd_y WHERE ds = '2026-01-01';\n", task=True)
        self.assertFalse(ok)
        self.assertIn("sql.compliance.no_schedule", codes)

    def test_rule8_unknown_scheduler(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\n-- schedule: 0 2 * * *\nINSERT INTO db.ads_x SELECT a FROM db.dwd_y WHERE ds = '2026-01-01';\n",
            task=True,
        )
        self.assertTrue(ok, codes)
        proc = run_engine(self.root, "sql", "check", "--file", str(self.root / "ads_x.sql"), "--task", "--scheduler", "no_such_scheduler")
        payload = json.loads(proc.stdout)
        self.assertIn("sql.compliance.scheduler_unknown", {i["code"] for i in payload["issues"]})

    def test_rule9_no_lineage(self) -> None:
        ok, codes = self._check(
            "-- table: db.ads_x\n-- schedule: 0 2 * * *\nINSERT INTO db.ads_x VALUES (1, '2026-01-01');\n", task=True
        )
        self.assertFalse(ok)
        self.assertIn("sql.compliance.no_lineage", codes)

    def test_soft_rules_are_warn_not_fail(self) -> None:
        # 写语句 + 有 FROM 无 WHERE：只应该出 WARN，不该 FAIL（rule 10）
        ok, codes = self._check("-- table: db.ads_x\nINSERT INTO db.ads_x SELECT a, b FROM db.dwd_y;\n")
        self.assertTrue(ok, codes)
        self.assertIn("sql.compliance.no_filter_warn", codes)

    def test_soft_rule_group_by_without_agg(self) -> None:
        # rule 14：有 GROUP BY 但没有聚合函数
        ok, codes = self._check(
            "-- table: db.ads_x\nINSERT INTO db.ads_x SELECT a, b FROM db.dwd_y WHERE ds = '2026-01-01' GROUP BY a, b;\n"
        )
        self.assertTrue(ok, codes)
        self.assertIn("sql.compliance.group_no_agg", codes)


# ---------------------------------------------------------------------------
# P4 数据测试
# ---------------------------------------------------------------------------
class TestingGateTests(LifecycleCase):
    def test_seed_passes(self) -> None:
        self.assertClean(4)

    def test_missing_report(self) -> None:
        (self.req / "test_report.md").unlink()
        self.assertGate(4, "test.report.missing")

    def test_failed_case(self) -> None:
        runs = self.load_json("test_runs.json")
        runs["runs"][0]["status"] = "FAILED"
        self.save_json("test_runs.json", runs)
        self.assertGate(4, "test.case.failed")

    def test_precondition_etl_broken(self) -> None:
        self.write("etl_dev_exec.json", "{}")
        self.assertGate(4, "test.precondition.etl")


# ---------------------------------------------------------------------------
# P5 部署
# ---------------------------------------------------------------------------
class DeployGateTests(LifecycleCase):
    def test_seed_passes(self) -> None:
        issues = [i for i in V.stage_gate(5, self.req, self.state) if i.severity in BLOCKING]
        self.assertEqual([i.code for i in issues], [])

    def test_missing_summary(self) -> None:
        (self.req / "delivery_summary.md").unlink()
        self.assertGate(5, "deploy.summary.missing")

    def test_short_summary(self) -> None:
        # 字符数 >=10 但行数 <10 → 命中 short 分支（不是 missing）
        self.write("delivery_summary.md", "# 交付摘要\n改动一张表。\n")
        self.assertGate(5, "deploy.summary.short")

    def test_invalid_deploy_log(self) -> None:
        self.write("deploy_log.json", "{bad json")
        self.assertGate(5, "deploy.log.invalid")

    def test_deploy_plan_missing(self) -> None:
        # deploy_plan 不在 stage_gate(5) 里，走专门的校验函数
        (self.req / "deploy_plan.json").unlink()
        codes = [i.code for i in V.validate_deploy_plan(self.req, TICKET)]
        self.assertIn("deploy_plan.missing", codes)

    def test_deploy_plan_bad_action(self) -> None:
        plan = self.load_json("deploy_plan.json")
        plan["items"][0]["action"] = "truncate"
        codes = [i.code for i in V.validate_deploy_plan_dict(plan, TICKET)]
        self.assertIn("deploy_plan.item_action", codes)


# ---------------------------------------------------------------------------
# P6 语义层
# ---------------------------------------------------------------------------
class SemanticGateTests(LifecycleCase):
    def test_seed_passes(self) -> None:
        issues = [i for i in V.stage_gate(6, self.req, self.state) if i.severity in BLOCKING]
        self.assertEqual([i.code for i in issues], [])

    def test_missing_summary(self) -> None:
        (self.req / "semantic_update_summary.md").unlink()
        self.assertGate(6, "semantic.summary.missing")

    def test_short_summary(self) -> None:
        self.write("semantic_update_summary.md", "# 语义摘要\n改了一个指标。\n")
        self.assertGate(6, "semantic.summary.short")

    def test_summary_without_model_info(self) -> None:
        body = "\n".join(f"- 第 {i} 条：做了些调整" for i in range(1, 12)) + "\n"
        self.write("semantic_update_summary.md", body)
        self.assertGate(6, "semantic.model_info.missing")


# ---------------------------------------------------------------------------
# 状态机转场（横切）
# ---------------------------------------------------------------------------
class TransitionTests(LifecycleCase):
    """状态机转场规则。种子项目已 finished，所以先把它拨回「进行中」。"""

    def setUp(self) -> None:
        super().setUp()
        self.state["finished"] = False
        self.state["current_phase"] = 5
        self.state["completed"] = [1, 2, 3, 4]
        self.save_state()

    def test_forward_advance_is_allowed(self) -> None:
        proc = run_engine(self.root, "advance", "--ticket", TICKET, "--phase", "6", "--reason", "P5 出口已过")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["current_phase"], 6)

    def test_skip_phase_is_rejected(self) -> None:
        proc = run_engine(self.root, "advance", "--ticket", TICKET, "--phase", "3", "--reason", "跳两级")
        self.assertNotEqual(proc.returncode, 0)

    def test_backward_needs_allow_back(self) -> None:
        proc = run_engine(self.root, "advance", "--ticket", TICKET, "--phase", "4", "--reason", "没带 allow-back")
        self.assertNotEqual(proc.returncode, 0)

    def test_backward_with_allow_back_is_allowed(self) -> None:
        proc = run_engine(
            self.root, "advance", "--ticket", TICKET, "--phase", "4", "--reason", "设计要改", "--allow-back"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["current_phase"], 4)

    def test_advance_after_finish_is_rejected(self) -> None:
        self.state["finished"] = True
        self.state["current_phase"] = 7
        self.save_state()
        proc = run_engine(self.root, "advance", "--ticket", TICKET, "--phase", "6", "--reason", "已完成还想改")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("已完成", proc.stdout + proc.stderr)

    def test_unsupported_phase_has_own_code(self) -> None:
        issues = V.stage_gate(9, self.req, self.state)
        self.assertIn("gate.unsupported_phase", [i.code for i in issues])


# ---------------------------------------------------------------------------
# 全链路：种子项目的每个阶段出口门都能被重新验证一遍
# ---------------------------------------------------------------------------
class FullLifecycleTests(LifecycleCase):
    def test_seed_reaches_finished(self) -> None:
        self.assertTrue(self.state["finished"])
        self.assertEqual(self.state["current_phase"], 7)
        self.assertEqual(sorted(self.state["completed"]), [1, 2, 3, 4, 5, 6])

    def test_every_stage_gate_still_passes_on_finished_project(self) -> None:
        for phase in (1, 2, 3, 4, 5, 6):
            with self.subTest(phase=phase):
                self.assertClean(phase)

    def test_transition_log_covers_every_phase(self) -> None:
        log = self.state.get("transition_log") or []
        messages = " ".join(str(row.get("message", "")) for row in log)
        for marker in ("P2 -> P3", "P3 -> P4", "P4 -> P5", "P5 -> P6", "流水线闭环"):
            with self.subTest(marker=marker):
                self.assertIn(marker, messages)

    def test_next_action_empty_after_finish(self) -> None:
        self.assertEqual(self.state.get("next_action"), "")

    def test_status_cli_reports_finished(self) -> None:
        proc = run_engine(self.root, "status", "--ticket", TICKET)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(TICKET, proc.stdout)


if __name__ == "__main__":
    unittest.main()
