# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""契约符合性：本仓发出的收录请求是否守 knowledge-ingest 契约。

契约所有者是 knowledge-base-plugin，本仓持一份字节相同的副本 +
`.sha256` 边车。这条测试盯两件事：
1. 副本没被偷偷改过（摘要与边车一致）；
2. 发送方真的照契约说话——会发的键都在契约里、source_plugin 名字对得上、
   消费方索引落在契约候选里、源码里不出现契约的占位短语。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.core import knowledge_ingest  # noqa: E402

CONTRACT_PATH = ROOT / "contract" / "knowledge-ingest-contract.json"


def load_contract():
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


class ContractVendorCopyTests(unittest.TestCase):
    def test_contract_file_exists(self):
        self.assertTrue(CONTRACT_PATH.exists(), "缺 contract/knowledge-ingest-contract.json（跑 sync_contract.py）")

    def test_sidecar_matches_file(self):
        sidecar = CONTRACT_PATH.with_suffix(".sha256")
        self.assertTrue(sidecar.exists(), "缺 .sha256 边车（跑 sync_contract.py）")
        actual = hashlib.sha256(CONTRACT_PATH.read_bytes()).hexdigest()
        self.assertEqual(sidecar.read_text(encoding="utf-8").strip(), actual)

    def test_contract_identity(self):
        contract = load_contract()
        self.assertEqual(contract["contract"], "knowledge-ingest")
        self.assertIn("data-development-plugin", contract["ingest"]["source_plugins"])
        self.assertIn(".data-dev/kb/index.json", contract["consumer_index_candidates"])


class RequestConformanceTests(unittest.TestCase):
    def test_every_emitted_key_is_declared(self):
        contract = load_contract()["ingest"]
        declared = set(contract["required"]) | set(contract["optional"])
        emitted = {
            "source_plugin",
            "task_id",
            "task_status",
            "domain",
            "table_id",
            "basic_info",
            "columns",
            "business_context",
            "calibers",
            "faq",
            "keywords",
            "source_artifacts",
            "artifact_root",
            "consumer_root",
            "ddl_sql",
            "schedule",
            "partition",
            "source_snapshot_at",
        }
        self.assertEqual(emitted - declared, set(), "本仓会发契约未声明的键")

    def test_source_plugin_name_matches_contract(self):
        contract = load_contract()["ingest"]
        text = pathlib.Path(knowledge_ingest.__file__).read_text(encoding="utf-8")
        self.assertIn("data-development-plugin", text)
        self.assertIn("data-development-plugin", contract["source_plugins"])

    def test_sender_does_not_emit_contract_phrases_for_absent_values(self):
        """缺值不发键；源码里不该把契约占位短语当兜底文案。"""
        contract = load_contract()["placeholder"]
        text = pathlib.Path(knowledge_ingest.__file__).read_text(encoding="utf-8")
        hits = [phrase for phrase in contract["phrases"] if phrase in text]
        self.assertEqual(hits, [], f"发送方源码里出现占位短语：{hits}")

    def test_consumer_index_path_is_declared(self):
        contract = load_contract()
        ddp_src = pathlib.Path(ROOT / "engine" / "ddp.py").read_text(encoding="utf-8")
        self.assertIn(".data-dev/kb/index.json", ddp_src, "ddp.py 里没有建 kb 索引的路径")
        self.assertIn(".data-dev/kb/index.json", contract["consumer_index_candidates"])


if __name__ == "__main__":
    unittest.main()
