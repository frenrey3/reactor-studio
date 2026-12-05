"""Pruebas unitarias del dominio: invariantes de escena, planes de corte y payloads."""

from __future__ import annotations

import unittest

from reactor_studio.config import MODEL_DURATIONS
from reactor_studio.domain.models import (
    DomainValidationError,
    TAKE_QUEUED,
    build_enqueue_payload,
    build_shot_plan,
    clamp_duration_for_model,
    clamp_resolution_for_model,
    new_scene,
    new_state,
    new_take,
    normalize_state,
    seconds_to_chunks,
    validate_scene_update,
)

LONGLIVE = "reactor/longlive-v2"
OMNI = "reactor/fast-h3-omni"


class DurationTest(unittest.TestCase):
    def test_longlive_durations_are_whole_seconds(self) -> None:
        for value in MODEL_DURATIONS[LONGLIVE]:
            self.assertEqual(float(value).is_integer(), True)

    def test_omni_durations_are_the_closed_enum(self) -> None:
        self.assertEqual(MODEL_DURATIONS[OMNI], (5.875, 8.0, 10.125, 12.25, 14.375))

    def test_snap_moves_to_nearest_allowed(self) -> None:
        snapped, adjusted = clamp_duration_for_model(OMNI, 9.0)
        self.assertEqual(snapped, 8.0)
        self.assertTrue(adjusted)

    def test_snap_keeps_exact_value(self) -> None:
        snapped, adjusted = clamp_duration_for_model(OMNI, 12.25)
        self.assertEqual(snapped, 12.25)
        self.assertFalse(adjusted)

    def test_unknown_model_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            clamp_duration_for_model("reactor/inexistente", 8)

    def test_resolution_falls_back_to_model_default(self) -> None:
        snapped, adjusted = clamp_resolution_for_model(LONGLIVE, "1920x1080")
        self.assertEqual(snapped, "1280x704")
        self.assertTrue(adjusted)


class ChunkMathTest(unittest.TestCase):
    def test_chunks_round_to_whole_model_chunks(self) -> None:
        # 1 chunk = 29 frames a 24 fps = 1.2083 s
        self.assertEqual(seconds_to_chunks(LONGLIVE, 8), 7)
        self.assertEqual(seconds_to_chunks(LONGLIVE, 58), 48)

    def test_chunks_never_exceed_one_run(self) -> None:
        self.assertEqual(seconds_to_chunks(LONGLIVE, 9999), 48)

    def test_models_without_chunks_raise(self) -> None:
        with self.assertRaises(DomainValidationError):
            seconds_to_chunks(OMNI, 8)


class SceneValidationTest(unittest.TestCase):
    def test_invalid_duration_without_model_change_raises(self) -> None:
        scene = new_scene("A", model=OMNI, duration=8.0)
        with self.assertRaises(DomainValidationError):
            validate_scene_update(scene, {"duration": 7.0})

    def test_model_change_snaps_duration_and_notices(self) -> None:
        scene = new_scene("A", model=LONGLIVE, duration=20)
        updated, notice = validate_scene_update(scene, {"model": OMNI})
        self.assertIn(updated["duration"], MODEL_DURATIONS[OMNI])
        self.assertIsNotNone(notice)
        self.assertIn("Duración ajustada", notice or "")

    def test_model_change_drops_unsupported_references(self) -> None:
        scene = new_scene("A", model=OMNI, duration=8.0)
        scene["reference_ids"] = ["ref-1", "ref-2"]
        scene["continuation"] = "frame"
        updated, notice = validate_scene_update(scene, {"model": LONGLIVE})
        self.assertEqual(updated["reference_ids"], [])
        self.assertEqual(updated["continuation"], "none")
        self.assertFalse(updated["generate_audio"])
        self.assertIn("no acepta", notice or "")

    def test_too_many_references_raises(self) -> None:
        scene = new_scene("A", model=OMNI, duration=8.0)
        with self.assertRaises(DomainValidationError):
            validate_scene_update(scene, {"reference_ids": [f"r{i}" for i in range(10)]})

    def test_unknown_reference_raises_when_vault_given(self) -> None:
        scene = new_scene("A", model=OMNI, duration=8.0)
        with self.assertRaises(DomainValidationError):
            validate_scene_update(scene, {"reference_ids": ["no-existe"]}, valid_reference_ids={"ok"})

    def test_prompt_length_is_enforced(self) -> None:
        scene = new_scene("A", model=LONGLIVE)
        with self.assertRaises(DomainValidationError):
            validate_scene_update(scene, {"prompt": "x" * 5001})

    def test_invalid_seed_raises(self) -> None:
        scene = new_scene("A", model=LONGLIVE)
        with self.assertRaises(DomainValidationError):
            validate_scene_update(scene, {"seed": -1})
        with self.assertRaises(DomainValidationError):
            validate_scene_update(scene, {"seed": True})

    def test_seed_can_be_cleared(self) -> None:
        scene = new_scene("A", model=LONGLIVE)
        scene["seed"] = 42
        updated, _ = validate_scene_update(scene, {"seed": None})
        self.assertIsNone(updated["seed"])


class EnqueuePayloadTest(unittest.TestCase):
    def _scene(self, **overrides):
        scene = new_scene("A", model=OMNI, prompt="Un faro al atardecer", duration=8.0)
        scene.update(overrides)
        return scene

    def test_minimal_payload(self) -> None:
        payload = build_enqueue_payload(self._scene())
        self.assertEqual(payload["prompt"], "Un faro al atardecer")
        self.assertEqual(payload["seconds"], 8.0)
        self.assertNotIn("reference_images", payload)

    def test_empty_prompt_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            build_enqueue_payload(self._scene(prompt="   "))

    def test_audio_without_image_or_continuation_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            build_enqueue_payload(self._scene(), reference_audios=["audio-1"])

    def test_audio_allowed_with_image(self) -> None:
        payload = build_enqueue_payload(
            self._scene(), reference_images=["img-1"], reference_audios=["audio-1"]
        )
        self.assertEqual(payload["reference_images"], ["img-1"])
        self.assertEqual(payload["reference_audios"], ["audio-1"])

    def test_keyframes_require_a_reference_image(self) -> None:
        with self.assertRaises(DomainValidationError):
            build_enqueue_payload(self._scene(), first_frame="kf-1")

    def test_frame_continuation_refuses_first_frame(self) -> None:
        with self.assertRaises(DomainValidationError):
            build_enqueue_payload(
                self._scene(continuation="frame"),
                reference_images=["img-1"],
                first_frame="kf-1",
                continue_from_clip_id="clip-1",
            )

    def test_latent_continuation_sets_mode(self) -> None:
        payload = build_enqueue_payload(
            self._scene(continuation="latent"), continue_from_clip_id="clip-1"
        )
        self.assertEqual(payload["continue_from_clip_id"], "clip-1")
        self.assertEqual(payload["continue_mode"], "latent")

    def test_continuation_without_source_clip_raises(self) -> None:
        with self.assertRaises(DomainValidationError):
            build_enqueue_payload(self._scene(continuation="latent"))

    def test_seed_is_forwarded_when_set(self) -> None:
        payload = build_enqueue_payload(self._scene(seed=1234))
        self.assertEqual(payload["seed"], 1234)

    def test_last_frame_allowed_with_frame_continuation(self) -> None:
        payload = build_enqueue_payload(
            self._scene(continuation="frame"),
            reference_images=["img-1"],
            last_frame="kf-2",
            continue_from_clip_id="clip-1",
        )
        self.assertEqual(payload["last_frame_image"], "kf-2")


class ShotPlanTest(unittest.TestCase):
    def test_first_scene_uses_set_shot_at_zero(self) -> None:
        plan = build_shot_plan([new_scene("A", prompt="p1", model=LONGLIVE, duration=10)])
        self.assertEqual(plan[0]["command"], "set_shot")
        self.assertEqual(plan[0]["at_session_chunk"], 0)

    def test_chunk_offsets_accumulate(self) -> None:
        scenes = [
            new_scene("A", prompt="p1", model=LONGLIVE, duration=10),
            new_scene("B", prompt="p2", model=LONGLIVE, duration=20),
            new_scene("C", prompt="p3", model=LONGLIVE, duration=8),
        ]
        plan = build_shot_plan(scenes)
        self.assertEqual(plan[0]["at_session_chunk"], 0)
        self.assertEqual(plan[1]["at_session_chunk"], plan[0]["chunks"])
        self.assertEqual(plan[2]["at_session_chunk"], plan[0]["chunks"] + plan[1]["chunks"])

    def test_hard_cut_uses_scene_cut(self) -> None:
        scenes = [
            new_scene("A", prompt="p1", model=LONGLIVE, duration=8),
            new_scene("B", prompt="p2", model=LONGLIVE, duration=8),
        ]
        scenes[1]["cut"] = "hard"
        plan = build_shot_plan(scenes)
        self.assertEqual(plan[1]["command"], "schedule_scene_cut")
        self.assertEqual(plan[1]["data"]["at_session_chunk"], plan[1]["at_session_chunk"])

    def test_soft_cut_uses_schedule_shot(self) -> None:
        scenes = [
            new_scene("A", prompt="p1", model=LONGLIVE, duration=8),
            new_scene("B", prompt="p2", model=LONGLIVE, duration=8),
        ]
        self.assertEqual(build_shot_plan(scenes)[1]["command"], "schedule_shot")


class StateTest(unittest.TestCase):
    def test_new_state_has_one_scene(self) -> None:
        state = new_state()
        self.assertEqual(len(state["scenes"]), 1)
        self.assertEqual(state["takes"], [])

    def test_normalize_accepts_legacy_jobs_key(self) -> None:
        state = normalize_state({"jobs": [{"id": "t1"}], "scenes": []})
        self.assertEqual(state["takes"], [{"id": "t1"}])
        self.assertEqual(len(state["scenes"]), 1)

    def test_normalize_rejects_non_object(self) -> None:
        with self.assertRaises(DomainValidationError):
            normalize_state([])

    def test_new_take_starts_queued_without_output(self) -> None:
        take = new_take(new_scene("A", model=LONGLIVE), session_id="ses-1", metadata="scene-id")
        self.assertEqual(take["status"], TAKE_QUEUED)
        self.assertIsNone(take["output_path"])
        self.assertEqual(take["session_id"], "ses-1")


if __name__ == "__main__":
    unittest.main()
