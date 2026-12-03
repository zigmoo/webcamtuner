"""Cup and mug instance masks in unmirrored, uncropped camera coordinates."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import math
import time

import cv2
import numpy as np
import onnxruntime as ort

MODEL = Path(__file__).resolve().parent.parent / "models" / "rtmdet" / "rtmdet-ins_tiny_640x640.onnx"
INPUT_SIZE = 640
CUP_CLASS = 41  # MMDetection's zero-based COCO class index for "cup"
MIN_SCORE = 0.35
NEAR_PERSON_SCORE = 0.14
DETECTION_INTERVAL = 0.25
FRESH_DETECTION_SECONDS = 0.75
CONTACT_MARGIN = 0.02
MEAN_BGR = np.array([103.53, 116.28, 123.675], dtype=np.float32)
STD_BGR = np.array([57.375, 57.12, 58.395], dtype=np.float32)


def person_contact_mask(person_alpha, size):
    """Allow a narrow gap around the connected person silhouette."""
    solid = (cv2.resize(person_alpha, size) >= .5).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid)
    if count == 1:
        return solid
    largest = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    silhouette = (labels == largest).astype(np.uint8)
    margin = max(2, round(min(size) * CONTACT_MARGIN))
    shape = (2 * margin + 1, 2 * margin + 1)
    return cv2.dilate(silhouette, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, shape))


def touches_person(support, contact):
    area = np.count_nonzero(support)
    required = max(3, min(24, math.ceil(.02 * area)))
    return np.count_nonzero(support & contact) >= required


def cup_alpha(dets, labels, masks, width, height, output_size, person_alpha=None):
    """Combine accepted cup pixels and remove padding before resizing."""
    alpha = None
    contact = None
    minimum = MIN_SCORE if person_alpha is None else NEAR_PERSON_SCORE
    for index in np.flatnonzero((labels[0] == CUP_CLASS) & (dets[0, :, 4] >= minimum)):
        left, top, right, bottom = dets[0, index, :4]
        x0, y0 = max(0, math.floor(left)), max(0, math.floor(top))
        x1, y1 = min(width, math.ceil(right)), min(height, math.ceil(bottom))
        if x0 >= x1 or y0 >= y1:
            continue
        mask = np.clip((masks[0, index, y0:y1, x0:x1] - 0.42) / 0.16, 0, 1)
        if person_alpha is not None:
            if contact is None:
                contact = person_contact_mask(person_alpha, (width, height))
            support = mask >= .5
            if dets[0, index, 4] < MIN_SCORE and np.count_nonzero(support) < max(24, width * height // 1200):
                continue
            if not touches_person(support, contact[y0:y1, x0:x1]):
                continue
        if alpha is None:
            alpha = np.zeros((height, width), dtype=np.float32)
        area = alpha[y0:y1, x0:x1]
        np.maximum(area, mask, out=area)
    if alpha is None or not alpha.any():
        return None
    return cv2.resize(alpha, output_size, interpolation=cv2.INTER_LINEAR)[..., None]


class MugSegmenter:
    def __init__(self, providers, model=MODEL):
        if not model.is_file():
            raise ValueError("Cup and mug model is missing. Reinstall WebcamTuner.")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        execution = [("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC"}),
                     "CPUExecutionProvider"] if "CUDAExecutionProvider" in providers else ["CPUExecutionProvider"]
        try:
            self.session = ort.InferenceSession(str(model), sess_options=options, providers=execution)
        except Exception as error:
            raise ValueError(f"Could not load the cup and mug model: {error}") from error

    def mask(self, frame, output_size, person_alpha=None):
        height, width = frame.shape[:2]
        scale = INPUT_SIZE / max(width, height)
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        image = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
        padded = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, dtype=np.float32)
        padded[:h, :w] = image
        padded -= MEAN_BGR
        padded /= STD_BGR
        pixels = np.ascontiguousarray(padded.transpose(2, 0, 1)[None])
        try:
            dets, labels, masks = self.session.run(["dets", "labels", "masks"], {"input": pixels})
            return cup_alpha(dets, labels, masks, w, h, output_size, person_alpha)
        except Exception as error:
            raise RuntimeError(f"Cup and mug detection failed: {error}") from error


class MugTrack:
    """Match one detected silhouette to its appearance in the current frame."""
    def __init__(self, gray, mask, x, y):
        self.x, self.y = x, y
        self.alpha = mask
        self.height, self.width = mask.shape
        self.patch = gray[y:y + self.height, x:x + self.width].copy()
        self.support = (mask >= .5).astype(np.uint8)

    def locate(self, gray, *, fresh_detection):
        if fresh_detection:
            radius = max(16, round(min(gray.shape) * .12))
            max_error = .10
        else:
            # An older detection needs a close match near its last position.
            radius = max(6, round(min(gray.shape) * .025))
            max_error = .04
        left, top = max(0, self.x - radius), max(0, self.y - radius)
        search = gray[top:self.y + self.height + radius, left:self.x + self.width + radius]
        if search.shape[0] < self.height or search.shape[1] < self.width:
            return None
        errors = cv2.matchTemplate(search, self.patch, cv2.TM_SQDIFF_NORMED, mask=self.support)
        np.nan_to_num(errors, copy=False, nan=1, posinf=1, neginf=1)
        error, _, (x, y), _ = cv2.minMaxLoc(errors)
        if error > max_error:
            return None
        self.x, self.y = left + x, top + y
        return self.x, self.y


class MugRetention:
    """Run sampled detection off the compositor and align masks to current pixels."""
    def __init__(self, providers):
        self.providers = providers
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="webcamtuner-mugs")
        self.model = None
        self.pending = None
        self.generation = 0
        self.reset()

    def reset(self):
        self.generation += 1
        self.tracks = []
        self.track_shape = None
        self.sampled_at = 0
        self.next_sample = 0

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)

    def detect(self, frame, person_alpha, generation, sampled_at):
        if self.model is None:
            self.model = MugSegmenter(self.providers)
        height, width = frame.shape[:2]
        alpha = self.model.mask(frame, (width, height), person_alpha)
        tracks = []
        if alpha is not None:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            matte = alpha[..., 0]
            count, labels, stats, _ = cv2.connectedComponentsWithStats((matte >= .35).astype(np.uint8))
            for index in range(1, count):
                x, y, w, h, area = stats[index]
                if area >= 24:
                    box = np.s_[y:y+h, x:x+w]
                    component = np.where(labels[box] == index, matte[box], 0)
                    if np.count_nonzero(component >= .5) >= 12:
                        tracks.append(MugTrack(gray, component, x, y))
        return generation, sampled_at, (height, width), tracks

    def mask(self, frame, output_size, person_alpha):
        now = time.monotonic()
        if self.pending is not None and self.pending.done():
            finished, self.pending = self.pending, None
            generation, sampled_at, shape, tracks = finished.result()
            # Existing tracks can survive missed detections if they still match.
            if generation == self.generation and tracks:
                self.sampled_at, self.track_shape, self.tracks = sampled_at, shape, tracks
        due = self.pending is None and now >= self.next_sample
        if not self.tracks and not due:
            return None
        height, width = frame.shape[:2]
        scale = min(1, INPUT_SIZE / max(width, height))
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        small = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
        if due:
            self.pending = self.executor.submit(self.detect, small, person_alpha, self.generation, now)
            self.next_sample = now + DETECTION_INTERVAL
        if not self.tracks or self.track_shape != small.shape[:2]:
            return None
        contact = person_contact_mask(person_alpha, size)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        alpha = np.zeros(small.shape[:2], dtype=np.float32)
        matched = []
        fresh_detection = now - self.sampled_at <= FRESH_DETECTION_SECONDS
        for track in self.tracks:
            position = track.locate(gray, fresh_detection=fresh_detection)
            if position is None:
                continue
            x, y = position
            box = np.s_[y:y + track.height, x:x + track.width]
            if not touches_person(track.support, contact[box]):
                continue
            region = alpha[box]
            np.maximum(region, track.alpha, out=region)
            matched.append(track)
        self.tracks = matched
        return cv2.resize(alpha, output_size)[..., None] if matched else None
