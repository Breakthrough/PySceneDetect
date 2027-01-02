#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2026 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
""":class:`TransnetV2Detector` detects cuts using the pretrained TransNetV2 neural network.

This detector is only available from the Python API, and requires the ``onnxruntime`` package
(``pip install "scenedetect[onnx]"``). Pass the path to a TransNetV2 ONNX model as `model_path`;
the reference implementation can be found at https://github.com/soCzech/TransNetV2.
"""

from logging import getLogger
from pathlib import Path

import cv2
import numpy as np

from scenedetect.common import FrameTimecode, Timecode, TimecodeLike
from scenedetect.detector import FlashFilter, SceneDetector

logger = getLogger("pyscenedetect")


class Detector:
    def __init__(self, threshold: float, flash_filter: FlashFilter):
        self.i = 0
        self.y_prev = 0
        self.threshold = threshold
        self.flash_filter = flash_filter

    def push(self, ys: np.ndarray, ts: np.ndarray) -> list[tuple[int, bool]]:
        """Return the presentation time of each frame, and if the frame is a cut."""
        predictions = (ys > self.threshold).astype(np.uint8)

        frames = []
        for y, t in zip(predictions, ts, strict=True):
            frames.append((t, bool(self.y_prev == 0 and y == 1 and self.i > 0)))
            self.y_prev = y
            self.i += 1

        return frames


class Predictor:
    def __init__(
        self,
        model_path: str | Path,
        flash_filter: FlashFilter,
        onnx_providers: list[str] | None,
        threshold,
    ):
        import onnxruntime as ort  # pyright: ignore[reportMissingImports]

        ort.set_default_logger_severity(3)

        if onnx_providers is None:
            onnx_providers = ort.get_available_providers()

        sess_opt = ort.SessionOptions()
        sess_opt.log_severity_level = 3

        self.session = ort.InferenceSession(model_path, sess_opt=sess_opt, providers=onnx_providers)

        self.pixels = None
        self.time = None

        self.det = Detector(threshold, flash_filter)

    def _inference(self, pixels: np.ndarray, time: np.ndarray):
        pred = np.array(self.session.run(["output"], {"input": pixels}))[0]

        frames = []
        for i in range(pred.shape[0]):
            frames.extend(self.det.push(pred[i, 25:75, 0], time[i, 25:75]))
        return frames

    def push(self, pixels: np.ndarray, time: np.ndarray):
        if self.pixels is None:
            self.pixels = pixels
            self.time = time

            return self._inference(
                np.stack(
                    (
                        np.tile(np.expand_dims(pixels[0], axis=0), (100, 1, 1, 1)),
                        np.concatenate(
                            (
                                np.tile(np.expand_dims(pixels[0], axis=0), (25, 1, 1, 1)),
                                pixels[:75],
                            ),
                            0,
                        ),
                    )
                ),
                np.stack(
                    (
                        np.tile(np.expand_dims(time[0], axis=0), (100,)),
                        np.concatenate(
                            (np.tile(np.expand_dims(time[0], axis=0), (25,)), time[:75]), 0
                        ),
                    )
                ),
            )
        else:
            # `self.time` is set in lockstep with `self.pixels` above, so it is non-None here.
            assert self.time is not None
            c1 = self.pixels
            c2 = pixels

            t1 = self.time
            t2 = time

            self.pixels = pixels
            self.time = time

            return self._inference(
                np.stack(
                    (np.concatenate((c1[25:], c2[:25]), 0), np.concatenate((c1[75:], c2[:75]), 0))
                ),
                np.stack(
                    (np.concatenate((t1[25:], t2[:25]), 0), np.concatenate((t1[75:], t2[:75]), 0))
                ),
            )


class TransnetV2Detector(SceneDetector):
    """Detects cuts using the pretrained TransNetV2 neural network.

    Frames are resized to 48x27 and converted to RGB, then processed in 100-frame windows by
    an ONNX Runtime model. The model's per-frame cut probabilities are thresholded and
    filtered with :class:`~scenedetect.detector.FlashFilter` to enforce `min_scene_len`.

    Arguments:
        model_path: Path to the TransNetV2 ONNX model. Its input tensor must be named
            ``input`` with shape ``(batch, 100, 27, 48, 3)`` (uint8, RGB), and its output
            tensor must be named ``output`` with per-frame cut probabilities.
        onnx_providers: ONNX Runtime execution providers to use. If None, uses all providers
            available on the current system.
        threshold: Minimum predicted probability, between 0.0 and 1.0, to consider a frame a
            cut.
        min_scene_len: Once a cut is detected, this much time must pass before a new one can
            be added to the scene list. Accepts an int (frames), float (seconds), or
            str (e.g. ``"0.6s"``, ``"00:00:00.600"``).
        filter_mode: Mode to use when filtering cuts to meet `min_scene_len`.
    """

    def __init__(
        self,
        model_path: str | Path = "tests/resources/transnetv2.onnx",
        onnx_providers: list[str] | None = None,
        threshold: float = 0.5,
        min_scene_len: TimecodeLike = 15,
        filter_mode: FlashFilter.Mode = FlashFilter.Mode.MERGE,
    ):
        super().__init__()

        self.px = np.zeros((2, 100, 27, 48, 3), dtype=np.uint8)
        self.time = np.zeros((2, 100), dtype=np.int64)

        self.blank = np.zeros(self.px.shape[2:], dtype=np.uint8)

        self.i = 0
        self.j = 0

        self.predictor = Predictor(
            model_path=model_path,
            flash_filter=FlashFilter(mode=filter_mode, length=min_scene_len),
            onnx_providers=onnx_providers,
            threshold=threshold,
        )
        # TODO(https://scenedetect.com/issue/168): Figure out a better long term plan for handling
        # `min_scene_len` which should be specified in seconds, not frames.
        self._flash_filter = FlashFilter(mode=filter_mode, length=min_scene_len)

    def mk_ft(self, pts: int):
        # Keep the exact time. A float can round a scene to just under the minimum length.
        t = Timecode(pts=int(pts), time_base=self.time_base)
        return FrameTimecode(t, fps=self._fps)

    def _filter_frames(self, frames: list[tuple[int, bool]]) -> list[FrameTimecode]:
        # The filter must get every frame, not only the cuts. It measures the minimum length from
        # the first frame it gets, and needs the frames after a merged group to end the group.
        cuts = []
        for pts, is_cut in frames:
            cuts += self._flash_filter.filter(self.mk_ft(pts), is_cut)
        return cuts

    def process_frame(self, timecode: FrameTimecode, frame_img: np.ndarray) -> list[FrameTimecode]:
        """Process the next frame."""

        self.time_base = timecode.time_base
        self._fps = timecode._rate

        pixels = cv2.resize(frame_img, (48, 27), interpolation=cv2.INTER_AREA)
        # Frames are BGR in OpenCV, but TransNetV2 expects RGB.
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB)

        self.px[self.j, self.i] = pixels
        self.time[self.j, self.i] = timecode.pts
        self.i += 1

        if self.i >= 100:
            frames = self.predictor.push(self.px[self.j], self.time[self.j])
            self.j = 1 - self.j
            self.i = 0

            return self._filter_frames(frames)
        else:
            return []

    def post_process(self, timecode: FrameTimecode) -> list[FrameTimecode]:
        """Writes a final scene cut if the last detected fade was a fade-out."""

        frames = []

        last_time = timecode.pts
        blank_frame = self.blank[:]

        self.px[self.j, self.i :] = blank_frame
        self.time[self.j, self.i :] = last_time
        frames.extend(self.predictor.push(self.px[self.j], self.time[self.j]))

        self.j = 1 - self.j

        self.px[self.j, :] = blank_frame
        self.time[self.j, :] = last_time
        frames.extend(self.predictor.push(self.px[self.j], self.time[self.j]))

        return self._filter_frames(frames)
