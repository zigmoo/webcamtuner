import sys
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from threading import Event

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from mug_mask import CUP_CLASS, MugRetention, MugTrack, cup_alpha
from process_preview import merge_mug_matte, mug_segmenter_for, validate_settings


class MugMaskTest(unittest.TestCase):
    def test_select_only_cup_pixels_in_the_camera_area(self):
        labels = np.array([[CUP_CLASS, CUP_CLASS, 0]])
        boxes = np.array([[[1, 1, 5, 5, .8], [0, 0, 6, 6, .05], [0, 0, 6, 6, .99]]])
        masks = np.ones((1, 3, 8, 8), np.float32)
        masks[0, 0, 1:5, 1] = 0
        alpha = cup_alpha(boxes, labels, masks, 6, 4, (6, 4))
        expected = np.zeros((4, 6, 1), np.float32)
        expected[1:4, 2:5] = 1
        np.testing.assert_array_equal(alpha, expected)
        labels[0, 0] = 0
        self.assertIsNone(cup_alpha(boxes, labels, masks, 6, 4, (6, 4)))

    def test_cup_detections_require_contact_with_the_main_person_silhouette(self):
        labels = np.array([[CUP_CLASS]])
        masks = np.ones((1, 1, 60, 90), np.float32)
        person = np.zeros((60, 90, 1), np.float32)
        person[10:46, 3:18] = 1
        person[20:27, 35:40] = 1
        connected = person.copy()
        connected[10:46, 17:35] = 1
        for score in (.16, .90):
            with self.subTest(score=score):
                boxes = np.array([[[36, 16, 51, 38, score]]])
                self.assertIsNone(cup_alpha(boxes, labels, masks, 90, 60, (90, 60), person))
                alpha = cup_alpha(boxes, labels, masks, 90, 60, (90, 60), connected)
                self.assertEqual(np.count_nonzero(alpha), 15 * 22)

    def test_sampled_detection_tracks_movement_and_discards_a_missing_mug(self):
        width, height = 160, 100
        rng = np.random.default_rng(104)
        frame = np.zeros((height, width, 3), np.uint8)
        frame[26:56, 38:68] = rng.integers(16, 224, (30, 30, 3), dtype=np.uint8)
        person = np.zeros((height, width, 1), np.float32)
        person[20:66, 12:39] = 1
        alpha = np.zeros_like(person)
        alpha[26:56, 38:68] = 1
        release = Event()

        class TestModel:
            def mask(self, frame, size, person_alpha):
                if not release.wait(2):
                    raise RuntimeError("Test did not release detector")
                return alpha

        worker = MugRetention([])
        worker.model = TestModel()
        try:
            self.assertIsNone(worker.mask(frame, (width, height), person))
            self.assertFalse(worker.pending.done())
            release.set()
            worker.pending.result(timeout=2)
            matrix = np.float32([[1, 0, 12], [0, 1, -7]])
            moved = cv2.warpAffine(frame, matrix, (width, height))
            moved_person = cv2.warpAffine(person[..., 0], matrix, (width, height))[..., None]
            expected = cv2.warpAffine(alpha[..., 0], matrix, (width, height))[..., None]
            np.testing.assert_array_equal(worker.mask(moved, (width, height), moved_person), expected)
            self.assertIsNone(worker.mask(np.zeros_like(frame), (width, height), moved_person))
        finally:
            release.set()
            worker.close()

    def test_stationary_track_survives_detector_misses_until_mug_leaves(self):
        width, height = 160, 100
        x, y, size = 38, 26, 30
        background = np.full((height, width, 3), 35, np.uint8)
        frame = background.copy()
        rng = np.random.default_rng(42)
        frame[y:y + size, x:x + size] = rng.integers(70, 224, (size, size, 3), dtype=np.uint8)
        person = np.zeros((height, width, 1), np.float32)
        person[17:68, 14:39] = 1
        expected = np.zeros_like(person)
        expected[y:y + size, x:x + size] = 1

        worker = MugRetention([])
        try:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            worker.tracks = [MugTrack(gray, np.ones((size, size), np.float32), x, y)]
            worker.track_shape = gray.shape
            worker.sampled_at = time.monotonic() - 3
            worker.next_sample = float('inf')
            for _ in range(3):
                worker.pending = Future()
                worker.pending.set_result((worker.generation, time.monotonic(), gray.shape, []))
                np.testing.assert_array_equal(worker.mask(frame, (width, height), person), expected)

            jitter = np.float32([[1, 0, 3], [0, 1, -2]])
            shifted = cv2.warpAffine(cv2.convertScaleAbs(frame, alpha=1.08), jitter, (width, height))
            shifted_person = cv2.warpAffine(person[..., 0], jitter, (width, height))[..., None]
            shifted_mask = cv2.warpAffine(expected[..., 0], jitter, (width, height))[..., None]
            np.testing.assert_array_equal(worker.mask(shifted, (width, height), shifted_person), shifted_mask)
            self.assertIsNone(worker.mask(background, (width, height), shifted_person))
            self.assertEqual(worker.tracks, [])
        finally:
            worker.close()

    def test_matching_stale_track_is_cleared_when_it_detaches_from_the_person(self):
        width, height = 160, 100
        frame = np.full((height, width, 3), 140, np.uint8)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        person = np.zeros((height, width, 1), np.float32)
        person[20:70, 20:72] = 1

        worker = MugRetention([])
        try:
            worker.tracks = [MugTrack(gray, np.ones((30, 26), np.float32), 70, 26)]
            worker.track_shape = gray.shape
            worker.sampled_at = time.monotonic() - 4
            worker.next_sample = float('inf')
            self.assertIsNotNone(worker.mask(frame, (width, height), person))

            moved_person = np.zeros_like(person)
            moved_person[20:70, 20:49] = 1
            self.assertIsNone(worker.mask(frame, (width, height), moved_person))
            self.assertEqual(worker.tracks, [])
        finally:
            worker.close()

    def test_preserve_person_alpha_and_add_mugs_in_place(self):
        person = np.zeros((4, 6, 1), np.float32)
        person[1:3, 1, 0] = .9
        mug = np.zeros_like(person)
        mug[2, 2:4, 0] = 1

        class TestModel:
            def mask(self, frame, size, person_alpha):
                self.frame = frame
                self.size = size
                self.person_alpha = person_alpha
                return mug

        model = TestModel()
        frame = np.zeros((8, 12, 3), np.uint8)
        actual = merge_mug_matte(frame, person, model)
        np.testing.assert_array_equal(actual, np.maximum(person, mug))
        self.assertIs(model.frame, frame)
        self.assertIs(model.person_alpha, person)
        self.assertEqual(model.size, (6, 4))
        self.assertIs(merge_mug_matte(frame, person, None), person)

    def test_setting_is_optional_and_requires_an_active_effect(self):
        settings = {"camera": "/dev/video2", "crop": {"zoom": 1, "centerX": .5, "centerY": .5},
                    "background": {"mode": "none"}}
        validate_settings(settings)
        self.assertIsNone(mug_segmenter_for({**settings, "keepMugs": True}, None))
        with self.assertRaisesRegex(ValueError, "Keep cups and mugs"):
            validate_settings({**settings, "keepMugs": "yes"})


if __name__ == "__main__":
    unittest.main()
