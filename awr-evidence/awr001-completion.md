# AWR-001 完成报告

工作项：口径指纹只覆盖契约字段，改备注不再让 SDS 失效。

## 改了什么

`engine/core/spec.py`：

- 新增 `contract_section(body)`，两种声明方式都认：文首 `<!-- contract:start -->…<!-- contract:end -->` 注释块，或二级标题 `## 口径` 到下一个一级/二级标题之间的正文。
- 新增 `spec_fingerprint_warnings(body)`，区段缺省时返回一条提示，不阻断转场。
- `spec_fingerprint(sds, body)` 改为只哈希口径区段（缺省时退回全文），payload 增加 `body_scope` 字段区分 `contract` / `full`。

## 三条 acceptance 的实测结果

| acceptance | 用例 | 结果 |
|---|---|---|
| 支持显式口径区段，指纹只覆盖该区段加目标表/字段映射/SQL 验证 | `contract_section_only` | 通过 |
| 未声明区段时退化为全文哈希并出一条 WARN | `fallback_warns` | 通过 |
| 回归覆盖两条路径：改备注指纹不变、改口径指纹变 | `regression_notes_vs_contract` | 通过 |

## baseline 与 acceptance

- baseline 在 `git worktree`（HEAD `3be02bb`）上跑，三项改动尚未应用：`3 failed`，EXIT=1。
- acceptance 在改动后的工作区跑：EXIT=0，全部通过。
- 报告文件：`awr-evidence/awr001-contract-fingerprint-baseline.txt`、`awr-evidence/awr001-contract-fingerprint.txt`。

## 说明

AWR 0.8.1 本机 check spawner 产 0 字节日志（`cmd /c echo hi` 也一样），因此这次验收由仓库自己的 pytest 执行，AWR 侧以 `locally_verified` 级证据登记，未冒充 AWR 亲自运行。
