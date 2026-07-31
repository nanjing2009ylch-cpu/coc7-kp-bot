from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from coc7_kp_bot.module_loader import lint_module


class ModuleLintTests(unittest.TestCase):
    def test_lint_sample_module(self) -> None:
        module_path = Path(__file__).resolve().parents[1] / "samples" / "haunted_manor_module.json"
        warnings = lint_module(module_path)
        self.assertIsInstance(warnings, list)

    def test_lint_detects_unreachable_node(self) -> None:
        module_path = Path(__file__).resolve().parents[1] / "samples" / "haunted_manor_module.json"
        data = json.loads(module_path.read_text(encoding="utf-8-sig"))
        data["story_nodes"].append(
            {
                "node_id": "orphan_node",
                "title": "孤立节点",
                "summary": "没有任何转入。",
                "location_id": "manor_gate",
                "objectives": ["无"],
                "allowed_actions": ["调查"],
                "transitions": [],
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad_module.json"
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            warnings = lint_module(p)

        self.assertTrue(any("节点不可达" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
