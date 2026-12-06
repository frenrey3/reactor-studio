import unittest

from reactor_studio.application.assistant_service import build_assistant_messages, parse_assistant_response


class AssistantServiceTest(unittest.TestCase):
    def test_parse_assistant_response_extracts_bible_section(self) -> None:
        response = (
            "ANÁLISIS:\nLas referencias muestran un mismo personaje.\n"
            "BIBLIA_PERSONAJES:\nLucía: chaqueta azul, cabello corto.\n"
            "PROMPT_REACTOR:\nLucía cruza la habitación en silencio.\n"
            "PROMPT_NEGATIVO:\nOjos deformes, parpadeo irregular."
        )

        parsed = parse_assistant_response(response)

        self.assertEqual(parsed["analysis"], "Las referencias muestran un mismo personaje.")
        self.assertEqual(parsed["proposed_bible"], "Lucía: chaqueta azul, cabello corto.")
        self.assertEqual(parsed["proposed_prompt"], "Lucía cruza la habitación en silencio.")
        self.assertEqual(parsed["proposed_negative_prompt"], "Ojos deformes, parpadeo irregular.")

    def test_parse_assistant_response_without_bible_keeps_existing_format(self) -> None:
        parsed = parse_assistant_response(
            "ANÁLISIS:\nLa escena es clara.\nPROMPT_REACTOR:\nUna persona entra en la sala."
        )

        self.assertEqual(parsed["analysis"], "La escena es clara.")
        self.assertEqual(parsed["proposed_bible"], "")
        self.assertEqual(parsed["proposed_prompt"], "Una persona entra en la sala.")
        self.assertEqual(parsed["proposed_negative_prompt"], "")

    def test_visual_extraction_task_requests_a_separate_bible_section(self) -> None:
        messages = build_assistant_messages(
            task="Extraer Biblia y prompt desde referencias visuales",
            character_bible="",
            scene_title="Escena 1",
            scene_prompt="",
            reference_images=[{"label": "Retrato", "data_uri": "data:image/png;base64,AA=="}],
        )

        developer_prompt = messages[0]["content"]
        self.assertIn("BIBLIA_PERSONAJES:", developer_prompt)
        self.assertIn("PROMPT_NEGATIVO:", developer_prompt)
        self.assertIn("ojos simétricos con mirada coherente", developer_prompt)
        self.assertIn("reglas de continuidad", developer_prompt)

    def test_text_only_model_forbids_picture_placeholders(self) -> None:
        messages = build_assistant_messages(
            task="Mejorar prompt para Reactor",
            character_bible="",
            scene_title="Escena 1",
            scene_prompt="Un hombre en una habitación",
            reference_images=[{"label": "Frame 1", "data_uri": "data:image/png;base64,AA=="}],
            model_label="LongLive 2 · Blocking",
            supports_references=False,
            aspect="16:9",
            supports_audio=False,
            duration=8.0,
        )
        developer_prompt = messages[0]["content"]
        self.assertIn("NUNCA escribas 'Picture 1'", developer_prompt)
        self.assertIn("16:9", developer_prompt)


if __name__ == "__main__":
    unittest.main()