from __future__ import annotations

import unittest
from pathlib import Path

from coc7_kp_bot.rulebook_ingest import RuleKnowledgeBase, ingest_rulebook_text


class RulebookIngestTests(unittest.TestCase):
    def test_ingest_and_search(self) -> None:
        sample = Path(__file__).resolve().parents[1] / "samples" / "coc7_rules_excerpt.txt"
        kb = ingest_rulebook_text(sample)
        self.assertGreaterEqual(len(kb.chunks), 3)

        hits = kb.search("SAN")
        self.assertTrue(hits)
        self.assertTrue(any("san" in chunk.tags for chunk in hits))

    def test_roundtrip(self) -> None:
        sample = Path(__file__).resolve().parents[1] / "samples" / "coc7_rules_excerpt.txt"
        kb = ingest_rulebook_text(sample)
        raw = kb.to_json()
        rebuilt = RuleKnowledgeBase.from_json(raw)
        self.assertEqual(len(kb.chunks), len(rebuilt.chunks))

    def test_tag_search(self) -> None:
        sample = Path(__file__).resolve().parents[1] / "samples" / "coc7_rules_excerpt.txt"
        kb = ingest_rulebook_text(sample)
        stats = kb.tag_stats()
        self.assertIn("san", stats)
        self.assertTrue(kb.search_by_tag("san"))


if __name__ == "__main__":
    unittest.main()
