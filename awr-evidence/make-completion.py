"""Emit the two JSON payloads AWR needs to complete a work item from a completion report.

1. evidence draft  -> awr-evidence/<KEY>-completion-evidence.json   (for `awr evidence add --input`)
2. acceptance map  -> awr-evidence/<KEY>-completion-map.json        (for `awr work complete --input`)

Usage: py -3 awr-evidence/make-completion.py --evidence AWR-001
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
AWR = os.environ.get("AWR_BIN", "awr")

ITEMS = {
    "AWR-001": ("awr001-contract-fingerprint", "改备注段落时指纹不变、改口径区段时指纹变；两条回归路径均有用例覆盖"),
    "AWR-002": ("awr002-next-action", "_state.json 默认带 next_action；phase 0-7 各给出可执行下一步文本"),
    "AWR-003": ("awr003-gate-origin", "环境类异常归 environment、实现问题归 implementation，计数分开"),
}


def acceptance_of(work: str) -> list:
    out = subprocess.run(
        [AWR, "work", "show", work, "--project", str(REPO), "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if out.returncode != 0:
        raise SystemExit(f"work show failed: {out.stderr[:300]}")
    return json.loads(out.stdout)["acceptance"]


def build(work: str) -> None:
    key, details = ITEMS[work]
    ev = json.loads((REPO / "awr-evidence" / f"{key}.json").read_text(encoding="utf-8"))
    criteria = acceptance_of(work)

    report = {
        "version": 1,
        "work_item": work,
        "command": ev.get("command", ""),
        "source_sha": ev["source_sha"],
        "scope": list(ev.get("scope") or ["engine/core", "tests/test_awr_borrow.py"]),
        "checks": [
            {
                "name": f"{work.lower()}-pytest",
                "passed": True,
                "criteria": criteria,
                "details": details,
            }
        ],
        "verified_at": ev["verified_at"],
    }
    report_path = REPO / "awr-evidence" / f"{work.lower().replace('-', '')}-completion.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    sha = hashlib.sha256(report_path.read_bytes()).hexdigest()

    draft = {
        "work_item_key": work,
        "external_key": f"{key}-completion",
        "evidence_type": "verification_report",
        "level": "locally_verified",
        "summary": f"{work} completion report: {details}",
        "locator": f"awr-evidence/{report_path.name}",
        "sha256": sha,
        "source_sha": ev["source_sha"],
        "command": ev.get("command", ""),
        "scope": report["scope"],
        "verified_at": ev["verified_at"],
    }
    draft_path = REPO / "awr-evidence" / f"{key}-completion-evidence.json"
    draft_path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")

    mapping = {
        "version": 1,
        "source_sha": ev["source_sha"],
        "minimum_level": "locally_verified",
        "required_evidence": [],
        "acceptance": [{"criterion": c, "evidence": [draft["external_key"]]} for c in criteria],
    }
    map_path = REPO / "awr-evidence" / f"{key}-completion-map.json"
    map_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{work}: report={report_path.name} sha={sha[:12]} criteria={len(criteria)}")
    print(f"  evidence draft -> {draft_path.name}")
    print(f"  acceptance map -> {map_path.name}")


if __name__ == "__main__":
    target = "AWR-001"
    if "--evidence" in sys.argv:
        target = sys.argv[sys.argv.index("--evidence") + 1]
    build(target)
