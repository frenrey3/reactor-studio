"""Pruebas unitarias del importador de guiones multi-formato."""

from __future__ import annotations

import unittest

from reactor_studio.config import MAX_SCRIPT_CHARS, MODEL_DURATIONS
from reactor_studio.domain.models import DomainValidationError
from reactor_studio.domain.script_parser import parse_script_document

LONGLIVE = "reactor/longlive-v2"
OMNI = "reactor/fast-h3-omni"

MARKDOWN = """# Escena 1 · Faro
Un faro sobre un acantilado al atardecer, olas rompiendo abajo.

# Escena 2 · Interior
Cabina del farero, luz cálida, polvo suspendido en el aire.
"""

PLAIN = """Un faro sobre un acantilado al atardecer.

Olas rompiendo contra la roca.

La puerta de la cabina se abre lentamente.
"""

SRT = """1
00:00:00,000 --> 00:00:04,000
Un faro al atardecer

2
00:00:04,000 --> 00:00:08,000
Olas rompiendo

3
00:00:20,000 --> 00:00:25,000
La cabina del farero
"""


class ScriptParserTest(unittest.TestCase):
    def test_markdown_headings_become_scenes(self) -> None:
        parsed = parse_script_document("guion.md", MARKDOWN)
        self.assertEqual(parsed["format"], "md")
        self.assertEqual(parsed["scene_count"], 2)
        self.assertIn("Faro", parsed["scenes"][0]["title"])
        self.assertIn("acantilado", parsed["scenes"][0]["prompt"])

    def test_plain_text_splits_by_paragraph(self) -> None:
        parsed = parse_script_document("guion.txt", PLAIN)
        self.assertEqual(parsed["format"], "txt")
        self.assertEqual(parsed["scene_count"], 3)

    def test_srt_buckets_by_time(self) -> None:
        parsed = parse_script_document("sub.srt", SRT)
        self.assertEqual(parsed["format"], "srt")
        self.assertGreaterEqual(parsed["scene_count"], 2)
        self.assertTrue(parsed["scenes"][0]["title"].startswith("SRT"))

    def test_durations_are_always_valid_for_the_model(self) -> None:
        for model in (LONGLIVE, OMNI):
            parsed = parse_script_document("guion.md", MARKDOWN, model=model)
            for scene in parsed["scenes"]:
                self.assertIn(scene["duration"], MODEL_DURATIONS[model])
                self.assertEqual(scene["model"], model)

    def test_timed_heading_duration_is_detected(self) -> None:
        parsed = parse_script_document("g.txt", "00:00 - 00:10 | Plano general\nUn faro.", model=LONGLIVE)
        self.assertEqual(parsed["scene_count"], 1)
        self.assertIn(parsed["scenes"][0]["duration"], MODEL_DURATIONS[LONGLIVE])

    def test_preamble_becomes_bible_excerpt(self) -> None:
        content = "PROYECTO: El faro\nTONO: Melancólico\n\n# Escena 1\nUn faro al atardecer."
        parsed = parse_script_document("g.md", content)
        self.assertIn("Melancólico", parsed["bible_excerpt"])

    def test_empty_content_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            parse_script_document("g.txt", "   ")

    def test_oversized_content_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            parse_script_document("g.txt", "a" * (MAX_SCRIPT_CHARS + 1))

    def test_unsupported_model_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            parse_script_document("g.txt", MARKDOWN, model="reactor/inexistente")

    def test_scene_cap_is_enforced(self) -> None:
        content = "\n\n".join(f"# Escena {i}\nCuerpo de la escena {i}." for i in range(1, 80))
        parsed = parse_script_document("g.md", content)
        self.assertLessEqual(parsed["scene_count"], 40)

    def test_srt_without_valid_blocks_falls_back_to_text(self) -> None:
        parsed = parse_script_document("g.srt", "esto no es un subtítulo válido")
        self.assertEqual(parsed["scene_count"], 1)

    def test_content_without_any_scene_text_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            parse_script_document("g.txt", "")


if __name__ == "__main__":
    unittest.main()
