"""AWR 借鉴第一批三项的验收用例。

这些用例按 AWR 的规矩先于实现存在：实现之前它们必须失败，
且失败原因必须是"断言不成立"（exit 1），不是"文件导入不了"（collection error）。
所以所有新 API 都用 getattr 探测，探测不到就断言失败。
"""

import unittest
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine.core import spec as spec_mod
from engine.core import state as state_mod
from engine.core import validators as val_mod


def _need(mod, name):
    fn = getattr(mod, name, None)
    assert fn is not None, "%s 缺少 %s" % (mod.__name__, name)
    return fn


BODY_WITH_CONTRACT = """# 工单 T-1 日活统计

背景：业务想看日活。
备注：这段随便改。

## 口径

- 日活 = 当日有登录行为的去重用户数
- 时区：Asia/Shanghai

## 实现说明

走离线表。
"""

BODY_NO_CONTRACT = """# 工单 T-2

背景：随手写的工单。
备注：没有口径区段。
"""

SDS = {
    "target_table": {"name": "dws_user_dau", "layer": "DWS", "domain": "user"},
    "field_mappings": [{"target": "dau", "source": "uid"}],
    "sql_validation": {"rows": 1},
}


# ---------- AWR-001 口径指纹 ----------



class AwrBorrowTests(unittest.TestCase):
    """AWR 借鉴第一批三项的验收用例。"""
    def test_contract_section_only(self):
        """改口径区段之外的正文，指纹不变。"""
        fp = _need(spec_mod, "spec_fingerprint")
        改前 = fp(SDS, BODY_WITH_CONTRACT)
        改后 = fp(SDS, BODY_WITH_CONTRACT.replace("这段随便改。", "这段被改掉了。"))
        assert 改前 == 改后, "改备注不改口径，指纹应当不变"


    def test_contract_section_edit_changes_fp(self):
        """改口径区段本身，指纹必须变。"""
        fp = _need(spec_mod, "spec_fingerprint")
        改前 = fp(SDS, BODY_WITH_CONTRACT)
        改后 = fp(SDS, BODY_WITH_CONTRACT.replace("当日有登录行为的去重用户数", "当日有下单行为的去重用户数"))
        assert 改前 != 改后, "改口径区段，指纹必须变"


    def test_fallback_warns(self):
        """未声明口径区段时退化为全文哈希，并给出 WARN 文本。"""
        warn = _need(spec_mod, "spec_fingerprint_warnings")
        msgs = warn(BODY_NO_CONTRACT)
        assert msgs, "缺省口径区段时应当给出一条 WARN"
        assert any("未声明口径区段" in m for m in msgs), "WARN 文本要说明未声明口径区段"


    def test_fallback_does_not_block(self):
        """退化路径不抛异常，且全文改动会让指纹变（说明确实是全文哈希）。"""
        fp = _need(spec_mod, "spec_fingerprint")
        改前 = fp(SDS, BODY_NO_CONTRACT)
        改后 = fp(SDS, BODY_NO_CONTRACT + "\n新增一句备注。\n")
        assert 改前 != 改后, "退化路径应当是全文哈希"


    def test_regression_notes_vs_contract(self):
        """两条路径同时成立：备注不变指纹，口径变指纹。"""
        fp = _need(spec_mod, "spec_fingerprint")
        base = fp(SDS, BODY_WITH_CONTRACT)
        note_only = fp(SDS, BODY_WITH_CONTRACT.replace("走离线表。", "走实时表。"))
        contract = fp(SDS, BODY_WITH_CONTRACT.replace("Asia/Shanghai", "UTC"))
        assert base == note_only, "改实现说明不算改口径"
        assert base != contract, "改时区就是改口径"


    def test_regression_contract_detected(self):
        """口径区段改动必须能被识别出来（不能漏报）。"""
        sec = _need(spec_mod, "contract_section")
        a = sec(BODY_WITH_CONTRACT)
        assert a, "声明了口径区段就要能取出来"
        b = sec(BODY_WITH_CONTRACT.replace("Asia/Shanghai", "UTC"))
        assert a != b, "取出的区段要随内容变化"


    # ---------- AWR-002 next_action ----------

    def test_state_has_next_action(self):
        st = state_mod.default_state("T-1", "标题", "正文", "hash")
        assert "next_action" in st, "default_state 必须带 next_action"
        assert st["next_action"] == "", "默认值应为空串"


    def test_state_next_action_required(self):
        st = state_mod.default_state("T-1", "标题", "正文", "hash")
        assert isinstance(st.get("next_action"), str)


    def test_transition_sets_next_action(self):
        fn = _need(state_mod, "next_action_for_phase")
        text = fn(2)
        assert text.strip(), "P2 要有非空的下一步"
        assert "P2" in text or "SQL" in text or "开发" in text, "P2 的下一步要指向 P2 入口动作"


    def test_transition_clears_next_action(self):
        fn = _need(state_mod, "next_action_for_phase")
        text = fn(7)
        assert text.strip(), "终态也要有说明，不能是空串"
        assert ("完成" in text) or ("终态" in text)


    def test_legacy_state_compat(self):
        fn = _need(state_mod, "ensure_next_action")
        legacy = {"ticket": "T-9", "current_phase": 1}
        out = fn(legacy)
        assert out.get("next_action") == "", "旧状态文件缺字段时补空串"


    def test_legacy_state_no_crash(self):
        fn = _need(state_mod, "ensure_next_action")
        assert fn({}) is not None


    # ---------- AWR-003 issue origin ----------

    def test_issue_has_origin(self):
        i = val_mod.Issue(code="X1", phase=3, severity="FAIL", message="m")
        d = i.to_dict()
        assert "origin" in d, "Issue 序列化要带 origin"
        assert d["origin"] == "implementation", "默认是实现类"


    def test_issue_origin_default(self):
        i = val_mod.Issue(code="X2", phase=3, severity="FAIL", message="m", origin="environment")
        assert i.to_dict()["origin"] == "environment"


    def test_env_failure_marked_environment(self):
        fn = _need(val_mod, "classify_exception")
        issue = fn(ConnectionError("数据库连不上"), phase=3)
        assert issue.to_dict()["origin"] == "environment"


    def test_env_failure_not_implementation(self):
        fn = _need(val_mod, "classify_exception")
        issue = fn(ValueError("SQL 语法错误：缺少 FROM"), phase=3)
        assert issue.to_dict()["origin"] != "environment", "SQL 写错不能算环境问题"


    def test_gate_counts_split(self):
        fn = _need(val_mod, "gate_counts")
        issues = [
            val_mod.Issue(code="A", phase=3, severity="FAIL", message="m"),
            val_mod.Issue(code="B", phase=3, severity="FAIL", message="m", origin="environment"),
        ]
        d = fn(issues)
        assert d["implementation"] == 1 and d["environment"] == 1


    def test_gate_counts_not_merged(self):
        fn = _need(val_mod, "gate_counts")
        env_only = [val_mod.Issue(code="C", phase=3, severity="FAIL", message="m", origin="environment")]
        d = fn(env_only)
        assert d["implementation"] == 0
        assert d["environment"] == 1


    def test_regression_engine_down(self):
        fn = _need(val_mod, "classify_exception")
        counts = _need(val_mod, "gate_counts")
        issues = [fn(TimeoutError("引擎超时"), phase=3)]
        d = counts(issues)
        assert d["environment"] > 0 and d["implementation"] == 0


    def test_regression_sql_violation(self):
        fn = _need(val_mod, "classify_exception")
        counts = _need(val_mod, "gate_counts")
        issues = [fn(ValueError("UPDATE 没有 WHERE"), phase=3)]
        assert counts(issues)["implementation"] > 0


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
