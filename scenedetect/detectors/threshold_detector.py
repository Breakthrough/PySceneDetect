#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2018 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
""":class:`ThresholdDetector` uses a set intensity as a threshold to detect cuts, which are
triggered when the average pixel intensity exceeds or falls below this threshold.

This detector is available from the command-line as the `detect-threshold` command.
"""

import typing as ty
import warnings
from enum import Enum
from logging import getLogger

import numpy

from scenedetect.common import FrameTimecode, TimecodeLike
from scenedetect.detector import SceneDetector

logger = getLogger("pyscenedetect")


class ThresholdDetector(SceneDetector):
    """Detects fast cuts/slow fades in from and out to a given threshold level.

    Detects both fast cuts and slow fades so long as an appropriate threshold
    is chosen (especially taking into account the minimum grey/black level).
    """

    class Method(Enum):
        """Method for ThresholdDetector to use when comparing frame brightness to the threshold."""

        FLOOR = 0
        """Fade out happens when frame brightness falls below threshold."""
        CEILING = 1
        """Fade out happens when frame brightness rises above threshold."""

    THRESHOLD_VALUE_KEY = "average_rgb"

    def __init__(
        self,
        threshold: float = 12.0,
        min_scene_len: TimecodeLike = 15,
        fade_bias: float = 0.0,
        add_final_scene: bool = False,
        method: Method = Method.FLOOR,
        block_size=None,
        min_out_length: TimecodeLike = 0,
    ):
        """
        Arguments:
            threshold:  8-bit intensity value that each pixel value (R, G, and B)
                must be <= to in order to trigger a fade in/out.
            min_scene_len:   Once a cut is detected, this much time must pass before a new one can
                be added to the scene list. Accepts an int (frames), float (seconds), or
                str (e.g. ``"0.6s"``, ``"00:00:00.600"``).
            fade_bias:  Float between -1.0 and +1.0 representing the percentage of
                timecode skew for the start of a scene (-1.0 causing a cut at the
                fade-to-black, 0.0 in the middle, and +1.0 causing the cut to be
                right at the position where the threshold is passed).
            add_final_scene:  Boolean indicating if the video ends on a fade-out to
                generate an additional scene at this timecode.
            method: How to treat `threshold` when detecting fade events.
            block_size: [DEPRECATED] DO NOT USE. For backwards compatibility.
            min_out_length: Minimum time in the faded out state before a new cut will be added.
                Accepts the same formats as min_scene_len. Fades shorter than this duration will
                be ignored. Defaults to 0, allowing fades of any duration. Durations given in
                seconds are rounded to the nearest frame.

        Raises:
            ValueError: `min_out_length` is a negative number.
        """
        if isinstance(min_out_length, (int, float)) and min_out_length < 0:
            raise ValueError("min_out_length must be non-negative.")
        if block_size is not None:
            warnings.warn(
                "The `block_size` argument is deprecated and will be removed in v0.8.",
                DeprecationWarning,
                stacklevel=2,
            )

        super().__init__()
        self.threshold = int(threshold)
        self.method = ThresholdDetector.Method(method)
        self.fade_bias = fade_bias
        self.min_scene_len = min_scene_len
        self.min_out_length = min_out_length
        self.processed_frame = False
        self.last_scene_cut: FrameTimecode | None = None
        # Whether to add an additional scene or not when ending on a fade out
        # (as cuts are only added on fade ins; see post_process() for details).
        self.add_final_scene = add_final_scene
        # Where the last fade (threshold crossing) was detected.
        self.last_fade: dict[str, ty.Any] = {
            "frame": None,  # FrameTimecode where the last detected fade is
            "type": None,  # type of fade, can be either 'in' or 'out'
        }
        self._fade_length = 0

    @property
    def event_buffer_length(self) -> int:
        # A fade can last arbitrarily long. Its split point is unknown until the fade-in.
        return self._fade_length

    @property
    def _brightness_metric_key(self) -> str:
        """The brightness column is independent of any additional subclass metrics."""
        return self.THRESHOLD_VALUE_KEY

    def get_metrics(self) -> list[str]:
        return [self._brightness_metric_key]

    def process_frame(
        self, timecode: FrameTimecode, frame_img: numpy.ndarray
    ) -> list[FrameTimecode]:
        """Process the next frame.

        Arguments:
            timecode: FrameTimecode of the current frame position.
            frame_img (numpy.ndarray or None): Video frame corresponding to `timecode`.

        Returns:
            List of FrameTimecodes where scene cuts have been detected.
        """
        # Initialize last scene cut point at the beginning of the frames of interest.
        if self.last_scene_cut is None:
            self.last_scene_cut = timecode

        cuts: list[FrameTimecode] = []

        # StatsManager keys do not identify the crop, interpolation or effective scale.
        # Always measure the actual input, even when reusing stats from a previous pass.
        frame_avg = numpy.mean(frame_img)
        if self.stats_manager is not None:
            self.stats_manager.set_metrics(timecode, {self._brightness_metric_key: frame_avg})

        if self.processed_frame:
            if self.last_fade["type"] == "in" and (
                (self.method == ThresholdDetector.Method.FLOOR and frame_avg < self.threshold)
                or (self.method == ThresholdDetector.Method.CEILING and frame_avg >= self.threshold)
            ):
                # Just faded out of a scene, wait for next fade in.
                self.last_fade["type"] = "out"
                self.last_fade["frame"] = timecode

            elif self.last_fade["type"] == "out" and (
                (self.method == ThresholdDetector.Method.FLOOR and frame_avg >= self.threshold)
                or (self.method == ThresholdDetector.Method.CEILING and frame_avg < self.threshold)
            ):
                # Both the scene and the fade-out must meet their minimum durations.
                if (timecode - self.last_scene_cut) >= self.min_scene_len and (
                    timecode - self.last_fade["frame"]
                ) >= self.min_out_length:
                    # Just faded into a new scene, compute timecode for the scene
                    # split based on the fade bias. Use frame-number arithmetic so the
                    # result is identical across backends - float seconds + framerate
                    # multiplication can land on a .5 rounding boundary and tip the
                    # frame number by 1 between PyAV (sub-microsecond PTS) and OpenCV
                    # (millisecond-truncated CAP_PROP_POS_MSEC).
                    f_out = self.last_fade["frame"]
                    duration_frames = timecode.frame_num - f_out.frame_num
                    split_frame_num = f_out.frame_num + round(
                        duration_frames * (1.0 + self.fade_bias) / 2.0
                    )
                    cuts.append(FrameTimecode(split_frame_num, fps=timecode))
                    self.last_scene_cut = timecode
                self.last_fade["type"] = "in"
                self.last_fade["frame"] = timecode
        else:
            # Initial state: faded out if the first frame is past the threshold for `method`.
            self.last_fade["frame"] = timecode
            if self.method == ThresholdDetector.Method.FLOOR:
                faded_out = frame_avg < self.threshold
            else:
                faded_out = frame_avg >= self.threshold
            self.last_fade["type"] = "out" if faded_out else "in"
        self._fade_length = self._fade_length + 1 if self.last_fade["type"] == "out" else 0
        self.processed_frame = True
        return cuts

    def post_process(self, timecode: FrameTimecode) -> list[FrameTimecode]:
        """Writes a final scene cut if the last detected fade was a fade-out.

        Only writes the scene cut if add_final_scene is true, and the last fade
        that was detected was a fade-out.  There is no bias applied to this cut
        (since there is no corresponding fade-in) so it will be located at the
        exact frame where the fade-out crossed the detection threshold. The fade-out
        must also meet min_out_length, including the last processed frame.
        """

        # If the last fade detected was a fade out, we add a corresponding new
        # scene break to indicate the end of the scene.  This is only done for
        # fade-outs, as a scene cut is already added when a fade-in is found.
        cuts: list[FrameTimecode] = []
        elapsed = timecode if self.last_scene_cut is None else timecode - self.last_scene_cut
        if (
            self.last_fade["type"] == "out"
            and self.add_final_scene
            and self.last_fade["frame"] is not None
            and elapsed >= self.min_scene_len
            # timecode is the last processed frame, so include it in the fade duration.
            and (timecode + 1 - self.last_fade["frame"]) >= self.min_out_length
        ):
            cuts.append(self.last_fade["frame"])
        return cuts
