"""Lightweight Silero VAD (ONNX Runtime) utterance segmenter for 16 kHz mono PCM."""

from __future__ import annotations

from collections import deque
from typing import Callable

import numpy as np


SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32 ms @ 16 kHz (native Silero VAD frame size)
FRAME_BYTES = FRAME_SAMPLES * 2  # int16 mono
FRAME_MS = FRAME_SAMPLES * 1000.0 / SAMPLE_RATE


class SileroOnnxVad:
    """Thin wrapper over silero_vad.onnx using single-threaded CPU ONNX Runtime."""

    def __init__(self, model_path: str) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            model_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, 64), dtype=np.float32)

    def speech_probability(self, frame_f32: np.ndarray) -> float:
        chunk = frame_f32.reshape(1, FRAME_SAMPLES).astype(np.float32, copy=False)
        inp = np.concatenate([self._context, chunk], axis=1)
        out, self._state = self._session.run(
            None,
            {"input": inp, "state": self._state, "sr": self._sr},
        )
        self._context = inp[:, -64:]
        return float(out.ravel()[0])


class SpeechSegmenter:
    """Segment continuous 512-sample 16 kHz frames into complete spoken utterances."""

    def __init__(
        self,
        scorer: Callable[[np.ndarray], float],
        *,
        reset_scorer: Callable[[], None] | None = None,
        speech_threshold: float = 0.5,
        min_speech_ms: float = 300.0,
        min_silence_ms: float = 1100.0,
        max_speech_ms: float = 8000.0,
        pre_roll_frames: int = 8,
    ) -> None:
        self._scorer = scorer
        self._reset_scorer = reset_scorer
        self.speech_threshold = float(speech_threshold)
        self.min_speech_frames = max(1, int(round(min_speech_ms / FRAME_MS)))
        self.min_silence_frames = max(1, int(round(min_silence_ms / FRAME_MS)))
        self.max_speech_frames = max(10, int(round(max_speech_ms / FRAME_MS)))
        self._pre_roll: deque[np.ndarray] = deque(maxlen=max(0, int(pre_roll_frames)))
        self._in_speech = False
        self._speech_frames: list[np.ndarray] = []
        self._voiced_count = 0
        self._silence_count = 0

    def reset(self) -> None:
        self._pre_roll.clear()
        self._in_speech = False
        self._speech_frames.clear()
        self._voiced_count = 0
        self._silence_count = 0
        if self._reset_scorer is not None:
            self._reset_scorer()

    def feed_pcm16(self, pcm_bytes: bytes) -> np.ndarray | None:
        if len(pcm_bytes) != FRAME_BYTES:
            return None
        frame = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        return self.feed_frame(frame)

    def feed_frame(self, frame_f32: np.ndarray) -> np.ndarray | None:
        prob = self._scorer(frame_f32)
        is_speech = prob >= self.speech_threshold

        if not self._in_speech:
            if is_speech:
                self._in_speech = True
                self._speech_frames = [*self._pre_roll, frame_f32]
                self._pre_roll.clear()
                self._voiced_count = 1
                self._silence_count = 0
            else:
                self._pre_roll.append(frame_f32)
            return None

        self._speech_frames.append(frame_f32)
        if is_speech:
            self._voiced_count += 1
            self._silence_count = 0
        else:
            self._silence_count += 1

        reached_silence = self._silence_count >= self.min_silence_frames
        reached_limit = len(self._speech_frames) >= self.max_speech_frames
        if not reached_silence and not reached_limit:
            return None

        frames = self._speech_frames
        voiced = self._voiced_count
        self._in_speech = False
        self._speech_frames = []
        self._voiced_count = 0
        self._silence_count = 0
        if self._reset_scorer is not None:
            self._reset_scorer()

        if voiced < self.min_speech_frames:
            return None
        return np.concatenate(frames)
