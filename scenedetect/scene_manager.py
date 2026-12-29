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
"""``scenedetect.scene_manager`` Module

This module implements :class:`SceneManager`, coordinates running a
:mod:`SceneDetector <scenedetect.detectors>` over the frames of a video
(:mod:`VideoStream <scenedetect.video_stream>`). Video decoding is done in a separate thread to
improve performance.

.. rubric:: Usage
   :name: usage

The following example shows basic usage of a :class:`SceneManager`:

.. code:: python

    from scenedetect import open_video, SceneManager, ContentDetector
    video = open_video(video_path)
    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector())
    # Detect all scenes in video from current position to end.
    scene_manager.detect_scenes(video)
    # `get_scene_list` returns a list of start/end position pairs
    # for each scene that was found.
    scenes = scene_manager.get_scene_list()

An optional callback can also be invoked on each detected scene, for example:

.. code:: python

    import numpy
    from scenedetect import open_video, SceneManager, ContentDetector
    from scenedetect.common import FramePosition

    # Callback to invoke on the first frame of every new scene detection.
    def on_new_scene(frame_img: numpy.ndarray, position: FramePosition):
        print("New scene found at frame %d." % position.frame_number)

    video = open_video(test_video_file)
    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector())
    scene_manager.detect_scenes(video=video, callback=on_new_scene)

To use a `SceneManager` with a webcam/device or existing `cv2.VideoCapture` device, use the
:class:`VideoCaptureAdapter <scenedetect.backends.opencv.VideoCaptureAdapter>` instead of
`open_video`.

.. rubric:: Storing Per-Frame Statistics
   :name: storing-per-frame-statistics

`SceneManager` can use an optional
:class:`StatsManager <scenedetect.stats_manager.StatsManager>` to save frame statistics to disk:

.. code:: python

    from scenedetect import open_video, ContentDetector, SceneManager, StatsManager
    video = open_video(test_video_file)
    scene_manager = SceneManager(stats_manager=StatsManager())
    scene_manager.add_detector(ContentDetector())
    scene_manager.detect_scenes(video=video)
    scene_list = scene_manager.get_scene_list()
    print_scenes(scene_list=scene_list)
    # Save per-frame statistics to disk.
    scene_manager.stats_manager.save_to_csv(csv_file=STATS_FILE_PATH)

The statsfile can be used to find a better threshold for certain inputs, or perform statistical
analysis of the video.
"""

import logging
import queue
import sys
import threading
import typing as ty
import warnings
from fractions import Fraction

import cv2
import numpy as np

from scenedetect.common import (
    CropRegion,
    CutList,
    FramePosition,
    Interpolation,
    SceneList,
    Timecode,
    TimecodeLike,
    parse_frame_or_time,
)
from scenedetect.detector import SceneDetector

# TODO(v0.8): Remove the import * below, for backwards compatibility with v0.6 only.
from scenedetect.output import *  # noqa: F403
from scenedetect.platform import tqdm
from scenedetect.stats_manager import StatsManager
from scenedetect.video_stream import FrameNumbering, VideoStream

logger = logging.getLogger("pyscenedetect")

# TODO: This value can and should be tuned for performance improvements as much as possible,
# until accuracy falls, on a large enough dataset. This has yet to be done, but the current
# value doesn't seem to have caused any issues at least.
DEFAULT_MIN_WIDTH: int = 256
"""The default minimum width a frame will be downscaled to when calculating a downscale factor."""

MAX_FRAME_QUEUE_LENGTH: int = 4
"""Maximum number of decoded frames which can be buffered while waiting to be processed."""

MAX_FRAME_SIZE_ERRORS: int = 16
"""Maximum number of frame size error messages that can be logged."""

PROGRESS_BAR_DESCRIPTION = "  Detected: %d | Progress"
"""Template to use for progress bar."""


def compute_downscale_factor(frame_width: int, effective_width: int = DEFAULT_MIN_WIDTH) -> float:
    """Get the optimal default downscale factor based on a video's resolution (currently only
    the width in pixels is considered).

    The resulting effective width of the video will be between frame_width and 1.5 * frame_width
    pixels (e.g. if frame_width is 200, the range of effective widths will be between 200 and 300).

    Arguments:
        frame_width: Actual width of the video frame in pixels.
        effective_width: Desired minimum width in pixels.

    Returns:
        int: The default downscale factor to use to achieve at least the target effective_width.
    """
    assert frame_width > 0 and effective_width > 0
    if frame_width < effective_width:
        return 1
    return frame_width / float(effective_width)


def expand_scenes_to_bounds(
    scenes: SceneList,
    start: FramePosition,
    end: FramePosition,
) -> SceneList:
    """Return a new scene list whose first scene starts at `start` and last scene ends at `end`.

    Useful when scenes were detected within a sub-region of a video (e.g. via the `time`
    command's `-s`/`-e`) but the caller wants the resulting clip boundaries to cover content
    outside that analysis window.

    Arguments:
        scenes: List of (start, end) FramePosition pairs.
        start: Desired start of the first scene.
        end: Desired end of the last scene.

    Returns:
        A new scene list with the outer endpoints replaced. The input is not modified.
        An empty input is returned unchanged.
    """
    if not scenes:
        return list(scenes)
    expanded = list(scenes)
    expanded[0] = (start, expanded[0][1])
    expanded[-1] = (expanded[-1][0], end)
    return expanded


def _resolve_end_time(
    start_time: TimecodeLike | None,
    end_time: TimecodeLike | None,
    frame_numbering: FrameNumbering,
) -> int | Timecode | None:
    """Translate a source end into the stream's frame-numbering coordinates."""
    if end_time is None:
        return None

    end = parse_frame_or_time(end_time)
    if isinstance(end, Fraction):
        return Timecode(pts=end.numerator, time_base=Fraction(1, end.denominator))

    if frame_numbering is FrameNumbering.RELATIVE and start_time is not None:
        start = parse_frame_or_time(start_time)
        if not isinstance(start, int):
            raise ValueError(
                "An integer end with a timestamp start requires source frame numbering. "
                "Use a timestamp end or source frame numbering."
            )
        return max(0, end - start)

    return end


def get_scenes_from_cuts(
    cut_list: CutList,
    start_pos: FramePosition,
    end_pos: FramePosition,
) -> SceneList:
    """Returns a list of tuples of start/end FramePositions for each scene based on a
    list of detected scene cuts/breaks.

    This function is called when using the :meth:`SceneManager.get_scene_list` method.
    The scene list is generated from a cutting list (:meth:`SceneManager.get_cut_list`),
    noting that scenes are contiguous from `start_pos` to the exclusive `end_pos`.
    If `cut_list` is empty, the resulting scene will span from `start_pos` to `end_pos`.

    Arguments:
        cut_list: List of FramePosition objects where scene cuts/breaks occur.
        start_pos: Start position of the first scene.
        end_pos: Exclusive end position of the last scene.
    Returns:
        List of (start_pos, end_pos) FramePosition pairs. Each scene includes its start
        position and excludes its end position.
    """

    # Scene list, where scenes are tuples of (start FramePosition, end FramePosition).
    scene_list = []
    if not cut_list:
        scene_list.append((start_pos, end_pos))
        return scene_list
    # Initialize last_cut to the first frame we processed, as it will be
    # the start position for the first scene in the list.
    last_cut = start_pos
    for cut in cut_list:
        scene_list.append((last_cut, cut))
        last_cut = cut
    # Last scene is from last cut to end of video.
    scene_list.append((last_cut, end_pos))

    return scene_list


##
## SceneManager Class Implementation
##


class SceneManager:
    """The SceneManager facilitates detection of scenes (:meth:`detect_scenes`) on a video
    (:class:`VideoStream <scenedetect.video_stream.VideoStream>`) using a detector
    (:meth:`add_detector`). Video decoding is done in parallel in a background thread.
    """

    def __init__(
        self,
        stats_manager: StatsManager | None = None,
    ):
        """
        Arguments:
            stats_manager: :class:`~scenedetect.stats_manager.StatsManager` to bind to this
                `SceneManager`. Can be accessed via the `stats_manager` property to save to disk.
        """
        self._cutting_list: list[FramePosition] = []
        self._detector_list: list[SceneDetector] = []
        # TODO(v1.0): This class should own a StatsManager instead of taking an optional one.
        # Expose a new `stats_manager` @property from the SceneManager, and either change the
        # `stats_manager` argument to to `store_stats: bool=False`, or lazy-init one.

        # TODO(v1.0): This class should own a VideoStream as well, instead of passing one
        # to the detect_scenes method. Concatenation is handled by VideoStreamConcat
        # (scenedetect.backends.concat).
        self._stats_manager: StatsManager | None = stats_manager

        # Position of the first frame accepted for detection.
        self._start_pos: FramePosition | None = None
        # Exclusive end of the detected range, including skipped frames.
        self._end_pos: FramePosition | None = None
        # Size of the decoded frames.
        self._frame_size: tuple[int, int] | None = None
        self._frame_size_errors: int = 0
        self._downscale: int = 1
        self._auto_downscale: bool = True
        # Interpolation method to use when downscaling. Defaults to linear interpolation
        # as a good balance between quality and performance.
        self._interpolation: Interpolation = Interpolation.LINEAR
        # Set by decode thread when an exception occurs.
        self._exception_info = None
        self._stop = threading.Event()

        self._frame_buffer: list[tuple[FramePosition, np.ndarray]] = []
        self._frame_buffer_size = 0
        self._crop = None

    @property
    def interpolation(self) -> Interpolation:
        """Interpolation method to use when downscaling frames. Must be one of cv2.INTER_*."""
        return self._interpolation

    @interpolation.setter
    def interpolation(self, value: Interpolation):
        self._interpolation = value

    @property
    def stats_manager(self) -> StatsManager | None:
        """Getter for the StatsManager associated with this SceneManager, if any."""
        return self._stats_manager

    @property
    def crop(self) -> CropRegion | None:
        """Portion of the frame to crop. Tuple of 4 ints in the form (X0, Y0, X1, Y1) where X0, Y0
        describes one point and X1, Y1 is another which describe a rectangle inside of the frame.
        Coordinates start from 0 and are inclusive. For example, with a 100x100 pixel video,
        (0, 0, 99, 99) covers the entire frame."""
        if self._crop is None:
            return None
        (x0, y0, x1, y1) = self._crop
        return (x0, y0, x1 - 1, y1 - 1)

    @crop.setter
    def crop(self, value: CropRegion):
        """Raises:
        ValueError: All coordinates must be >= 0.
        """
        if value is None:
            self._crop = None
            return
        if not (len(value) == 4 and all(isinstance(v, int) for v in value)):
            raise TypeError("crop region must be tuple of 4 ints")
        # Verify that the provided crop results in a non-empty portion of the frame.
        if any(coordinate < 0 for coordinate in value):
            raise ValueError("crop coordinates must be >= 0")
        (x0, y0, x1, y1) = value
        # Internally we store the value in the form used to de-reference the image, which must be
        # one-past the end.
        self._crop = (min(x0, x1), min(y0, y1), max(x0, x1) + 1, max(y0, y1) + 1)

    @property
    def downscale(self) -> int:
        """Factor to downscale each frame by. Will always be >= 1, where 1
        indicates no scaling. Will be ignored if auto_downscale=True."""
        return self._downscale

    @downscale.setter
    def downscale(self, value: int):
        """Set to 1 for no downscaling, 2 for 2x downscaling, 3 for 3x, etc..."""
        if value < 1:
            raise ValueError("Downscale factor must be a positive integer >= 1!")
        if self.auto_downscale:
            logger.warning("Downscale factor will be ignored because auto_downscale=True!")
        if value is not None and not isinstance(value, int):
            logger.warning("Downscale factor will be truncated to integer!")
            value = int(value)
        self._downscale = value

    @property
    def auto_downscale(self) -> bool:
        """If set to True, will automatically downscale based on video frame size.

        Overrides `downscale` if set."""
        return self._auto_downscale

    @auto_downscale.setter
    def auto_downscale(self, value: bool):
        self._auto_downscale = value

    def add_detector(self, detector: SceneDetector) -> None:
        """Add/register a SceneDetector (e.g. ContentDetector, ThresholdDetector) to
        run when detect_scenes is called. The SceneManager owns the detector object,
        so a temporary may be passed.

        Arguments:
            detector (SceneDetector): Scene detector to add to the SceneManager.
        """

        detector.stats_manager = self._stats_manager
        if self._stats_manager is not None:
            self._stats_manager.register_metrics(detector.get_metrics())

        self._detector_list.append(detector)

        self._frame_buffer_size = max(detector.event_buffer_length, self._frame_buffer_size)

    def get_num_detectors(self) -> int:
        """Get number of registered scene detectors added via add_detector."""
        return len(self._detector_list)

    def clear(self) -> None:
        """Clear all cuts/scenes and resets the SceneManager's position.

        Any statistics generated are still saved in the StatsManager object passed to the
        SceneManager's constructor, and thus, subsequent calls to detect_scenes, using the same
        frame source seeked back to the original time (or beginning of the video) will use the
        cached frame metrics that were computed and saved in the previous call to detect_scenes.
        """
        self._cutting_list.clear()
        self._end_pos = None
        self._start_pos = None
        self._frame_size = None
        self.clear_detectors()

    def clear_detectors(self) -> None:
        """Remove all scene detectors added to the SceneManager via add_detector()."""
        self._detector_list.clear()

    def get_scene_list(self, start_in_scene: bool = False) -> SceneList:
        """Return a list of tuples of start/end FramePositions for each detected scene.

        Arguments:
            start_in_scene: Assume the video begins in a scene. This means that when detecting
                fast cuts with `ContentDetector`, if no cuts are found, the resulting scene list
                will contain a single scene spanning the processed range (instead of no scenes).
                When detecting fades with `ThresholdDetector`, the beginning portion of the video
                will always be included until the first fade-out event is detected.

        Returns:
            List of (start_pos, end_pos) FramePosition pairs with exclusive end positions.
        """
        if self._start_pos is None or self._end_pos is None:
            return []
        cut_list = self._get_cutting_list()
        # If we didn't actually detect any cuts, make sure the resulting scene_list is empty
        # unless start_in_scene is True.
        if not cut_list and not start_in_scene:
            return []
        scene_list = get_scenes_from_cuts(
            cut_list=cut_list, start_pos=self._start_pos, end_pos=self._end_pos
        )
        return scene_list

    def _get_cutting_list(self) -> list[FramePosition]:
        """Return unique cut positions sorted by frame number."""
        if not self._cutting_list:
            return []
        # Ensure all cuts are unique by using a set to remove all duplicates.
        return sorted(set(self._cutting_list), key=lambda position: position.frame_number)

    def _process_frame(
        self,
        position: FramePosition,
        frame_im: np.ndarray,
        callback: ty.Callable[[np.ndarray, FramePosition], None] | None = None,
    ) -> bool:
        """Add any cuts detected with the current frame to the cutting list. Returns True if any new
        cuts were detected, False otherwise."""
        new_cuts = False
        # TODO(https://scenedetect.com/issues/283): Ensure the buffer covers delayed cuts from
        # every detector.
        self._frame_buffer.append((position, frame_im))
        # Keep recent processed images so callbacks can match them to cut positions.
        self._frame_buffer = self._frame_buffer[-(self._frame_buffer_size + 1) :]
        for detector in self._detector_list:
            cuts = detector.process_frame(position, frame_im)
            self._cutting_list += cuts
            new_cuts = bool(cuts)
            if callback:
                for cut in cuts:
                    for position, frame in self._frame_buffer:
                        if cut == position:
                            callback(frame, position)
        return new_cuts

    def _post_process(self, position: FramePosition) -> None:
        """Add remaining cuts to the cutting list, after processing the last frame."""
        for detector in self._detector_list:
            self._cutting_list += detector.post_process(position)

    def stop(self) -> None:
        """Stop the current :meth:`detect_scenes` call, if any. Thread-safe."""
        self._stop.set()

    def detect_scenes(
        self,
        video: VideoStream | None = None,
        duration: TimecodeLike | None = None,
        end_time: TimecodeLike | None = None,
        frame_skip: int = 0,
        show_progress: bool = False,
        callback: ty.Callable[[np.ndarray, FramePosition], None] | None = None,
        frame_source: VideoStream | None = None,
    ) -> int:
        """Perform scene detection on the given video using the added SceneDetectors, returning the
        number of frames read. Results can be obtained by calling :meth:`get_scene_list` or
        :meth:`get_cut_list`.

        Video decoding is performed in a background thread to allow scene detection and frame
        decoding to happen in parallel. Detection will continue until no more frames are left,
        the specified duration or end time has been reached, or :meth:`stop` was called.

        Arguments:
            video: VideoStream obtained from either `scenedetect.open_video`, or by creating
                one directly (e.g. `scenedetect.backends.opencv.VideoStreamCv2`).
            duration: Number of frames or elapsed time to process from the next unread frame.
                Elapsed time is measured from that frame's timestamp. Cannot be specified if
                `end_time` is set.
            end_time: Exclusive frame ordinal or timestamp cutoff. Frame ordinals use the video's
                `frame_numbering`; timestamps use its timeline. Cannot be specified if `duration`
                is set.
            frame_skip: Not recommended except for extremely high framerate videos.
                Number of frames to skip (i.e. process every 1 in N+1 frames,
                where N is frame_skip), speeding up detection at the expense of accuracy.
                `frame_skip` **must** be 0 (the default) when using a StatsManager.
            show_progress: If True, and the ``tqdm`` module is available, displays
                progress in frames or seconds, with an estimated time remaining when
                a suitable total is known.
            callback: If set, called with (image, FramePosition) for cuts reported during frame
                processing whose images remain buffered.
            frame_source: [DEPRECATED] DO NOT USE. For compatibility with previous version.
                :meta private:
        Returns:
            int: Number of frames read, including frames skipped for detection.
        Raises:
            ValueError: `frame_skip` **must** be 0 (the default) if the SceneManager
                was constructed with a StatsManager object.
        """
        # TODO(v0.8): Remove `frame_source` entirely; the `DeprecationWarning` below has shipped.
        if frame_source is not None:
            warnings.warn(
                "The `frame_source` argument is deprecated, use `video` instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            video = frame_source
        # TODO(v0.8): Remove default value for `video` after `frame_source` is removed.
        if video is None:
            raise TypeError("detect_scenes() missing 1 required positional argument: 'video'")
        if frame_skip > 0 and self.stats_manager is not None:
            raise ValueError("frame_skip must be 0 when using a StatsManager.")
        if duration is not None and end_time is not None:
            raise ValueError("duration and end_time cannot be set at the same time!")
        start_frame_num: int = video.frame_number
        stop_at = parse_frame_or_time(end_time) if end_time is not None else None
        length = parse_frame_or_time(duration) if duration is not None else None

        if length == 0:
            return 0
        if isinstance(length, int):
            stop_at = start_frame_num + 1 + length
        duration_seconds = length if isinstance(length, Fraction) else None

        effective_frame_size = video.frame_size
        if self._crop:
            logger.debug(
                f"Crop set: top left = {self._crop[0:2]}, bottom right = {self._crop[2:4]}"
            )
            # `_crop` is stored one-past-the-end, so step back to the inclusive coordinates.
            x0, y0, x1, y1 = self._crop
            x1, y1 = x1 - 1, y1 - 1
            min_x, min_y = (min(x0, x1), min(y0, y1))
            max_x, max_y = (max(x0, x1), max(y0, y1))
            frame_width, frame_height = video.frame_size
            if min_x >= frame_width or min_y >= frame_height:
                raise ValueError("crop starts outside video boundary")
            if max_x >= frame_width or max_y >= frame_height:
                logger.warning("Warning: crop ends outside of video boundary.")
            effective_frame_size = (
                1 + min(max_x, frame_width - 1) - min_x,
                1 + min(max_y, frame_height - 1) - min_y,
            )
        # Calculate downscale factor and log effective resolution.
        if self.auto_downscale:
            downscale_factor = compute_downscale_factor(max(effective_frame_size))
        else:
            downscale_factor = self.downscale
        logger.debug(
            "Processing resolution: %d x %d, downscale: %1.1f",
            int(effective_frame_size[0] / downscale_factor),
            int(effective_frame_size[1] / downscale_factor),
            downscale_factor,
        )

        total: int | Fraction | None = None
        start_seconds: Fraction | None = None

        if isinstance(stop_at, Fraction) or duration_seconds is not None:
            next_timecode = video.peek_timecode()
            if next_timecode is None:
                return 0

            start_seconds = next_timecode.seconds
            if duration_seconds is not None:
                stop_at = start_seconds + duration_seconds

            assert isinstance(stop_at, Fraction)
            total = max(0, stop_at - start_seconds)
        elif isinstance(stop_at, int):
            total = max(0, stop_at - start_frame_num - 1)
        elif show_progress:
            frame_count = video.frame_count
            if frame_count is not None and video.frame_numbering is FrameNumbering.SOURCE:
                total = max(0, frame_count - start_frame_num - 1)
            else:
                video_duration = video.duration
                if video_duration is not None:
                    next_timecode = video.peek_timecode()
                    if next_timecode is None:
                        return 0
                    start_seconds = next_timecode.seconds
                    total = max(0, video_duration - start_seconds)

        progress_bar = None
        if show_progress:
            progress_bar = tqdm(
                total=float(total) if isinstance(total, Fraction) else total,
                unit="s" if start_seconds is not None else "frames",
                desc=PROGRESS_BAR_DESCRIPTION % 0,
                dynamic_ncols=True,
            )

        frame_queue = queue.Queue(MAX_FRAME_QUEUE_LENGTH)
        self._stop.clear()
        decode_thread = threading.Thread(
            target=SceneManager._decode_thread,
            args=(self, video, frame_skip, downscale_factor, stop_at, frame_queue),
            daemon=True,
        )
        decode_thread.start()
        frame_im = None
        end_pos: FramePosition | None = None
        progress = 0

        logger.info("Detecting scenes...")
        try:
            while not self._stop.is_set():
                next_frame, position = frame_queue.get()
                if next_frame is None:
                    end_pos = position
                    break
                frame_im = next_frame
                assert frame_im is not None
                new_cuts = self._process_frame(position, frame_im, callback)
                if progress_bar is not None:
                    if new_cuts:
                        progress_bar.set_description(
                            PROGRESS_BAR_DESCRIPTION % len(self._cutting_list), refresh=False
                        )
                    if start_seconds is None:
                        completed = position.frame_number - start_frame_num
                    else:
                        completed = float(position.timecode.seconds - start_seconds)

                    completed = max(progress, completed)
                    progress_bar.update(completed - progress)
                    progress = completed
        finally:
            if progress_bar is not None:
                progress_bar.set_description(
                    PROGRESS_BAR_DESCRIPTION % len(self._cutting_list), refresh=True
                )
                progress_bar.close()
            # The decode thread must never be abandoned, even if a detector or callback
            # raises above: an orphaned daemon thread keeps the VideoStream alive until
            # interpreter shutdown, where finalizing it (or killing the thread mid-decode)
            # can crash process exit. Signal it to stop, then keep unblocking any pending
            # puts until it exits.
            self._stop.set()
            while decode_thread.is_alive():
                while not frame_queue.empty():
                    frame_queue.get_nowait()
                decode_thread.join(timeout=0.1)

        if self._exception_info is not None:
            exc = self._exception_info[1]
            assert exc is not None
            raise exc.with_traceback(self._exception_info[2])

        last_pos = video.position
        if last_pos is not None and frame_im is not None:
            if end_pos is None:
                # Preserve the existing boundary when detection is stopped manually.
                end_pos = FramePosition(
                    timecode=last_pos.timecode,
                    frame_number=last_pos.frame_number + 1,
                    frame_rate=last_pos.frame_rate,
                )
            self._end_pos = end_pos
            self._post_process(end_pos)

        return video.frame_number - start_frame_num

    def _decode_thread(
        self,
        video: VideoStream,
        frame_skip: int,
        downscale_factor: float,
        stop_at: int | Fraction | None,
        out_queue: queue.Queue,
    ):
        frames_to_skip = 0
        end_pos: FramePosition | None = None
        try:
            while not self._stop.is_set():
                next_timecode = None
                if isinstance(stop_at, int) and video.frame_number + 1 >= stop_at:
                    next_timecode = video.peek_timecode()
                    break
                if isinstance(stop_at, Fraction):
                    next_timecode = video.peek_timecode()
                    if next_timecode is None or next_timecode.seconds >= stop_at:
                        break

                skipping = frames_to_skip > 0
                frame_im = None
                # We don't do any kind of locking here since the worst-case of this being wrong
                # is that we do some extra work, and this function should never mutate any data
                # (all of which should be modified under the GIL).
                frame_im = video.read(decode=not skipping)
                if frame_im is False:
                    next_timecode = None
                    break
                if skipping:
                    frames_to_skip -= 1
                    continue
                assert isinstance(frame_im, np.ndarray)
                # Verify the decoded frame size against the video container's reported
                # resolution, and also verify that consecutive frames have the correct size.
                decoded_size = (frame_im.shape[1], frame_im.shape[0])
                if self._frame_size is None:
                    self._frame_size = decoded_size
                    if video.frame_size != decoded_size:
                        logger.warning(
                            f"WARNING: Decoded frame size ({decoded_size}) does not match "
                            f" video resolution {video.frame_size}, possible corrupt input."
                        )
                elif self._frame_size != decoded_size:
                    self._frame_size_errors += 1
                    if self._frame_size_errors <= MAX_FRAME_SIZE_ERRORS:
                        logger.error(
                            f"ERROR: Frame at {video.position!s} has incorrect size and "
                            f"cannot be processed: decoded size = {decoded_size}, "
                            f"expected = {self._frame_size}. Video may be corrupt."
                        )
                    if self._frame_size_errors == MAX_FRAME_SIZE_ERRORS:
                        logger.warning(
                            "WARNING: Too many errors emitted, skipping future messages."
                        )
                    # Skip processing frames that have an incorrect size.
                    continue

                if self._crop:
                    (x0, y0, x1, y1) = self._crop
                    frame_im = frame_im[y0:y1, x0:x1]

                if downscale_factor > 1.0:
                    frame_im = cv2.resize(
                        frame_im,
                        (
                            max(1, round(frame_im.shape[1] / downscale_factor)),
                            max(1, round(frame_im.shape[0] / downscale_factor)),
                        ),
                        interpolation=self._interpolation.value,
                    )

                # Set the start position now that we decoded at least the first frame.
                if self._start_pos is None:
                    self._start_pos = video.position

                out_queue.put((frame_im, video.position))
                frames_to_skip = frame_skip
            if not self._stop.is_set():
                last_pos = video.position
                if last_pos is not None:
                    if next_timecode is None:
                        end_pos = video.get_end_position()
                    else:
                        end_pos = FramePosition(
                            timecode=next_timecode,
                            frame_number=last_pos.frame_number + 1,
                            frame_rate=last_pos.frame_rate,
                        )

        # If *any* exceptions occur, we re-raise them in the main thread so that the caller of
        # detect_scenes can handle it.
        except KeyboardInterrupt:
            logger.debug("Received KeyboardInterrupt.")
            self._stop.set()
        except BaseException:
            logger.critical("Fatal error: Exception raised in decode thread.")
            self._exception_info = sys.exc_info()
            self._stop.set()

        finally:
            # Make sure main thread stops processing loop.
            out_queue.put((None, end_pos))

    #
    # Deprecated Methods
    #

    def get_cut_list(
        self,
        show_warning: bool = True,
    ) -> CutList:
        """[DEPRECATED] Return a list of FramePositions of the detected scene changes/cuts.

        Unlike get_scene_list, the cutting list returns a list of FramePositions representing
        the point in the input video where a new scene was detected, and thus the frame
        where the input should be cut/split. The cutting list, in turn, is used to generate
        the scene list, noting that each scene is contiguous starting from the first frame
        and ending at the last frame detected.

        Arguments:
            show_warning: If False, suppresses the deprecation warning.

        Returns:
            List of FramePosition objects denoting the positions where a scene change
            was detected in the input video, which can also be passed to external tools
            for automated splitting of the input into individual scenes.

        """
        if show_warning:
            warnings.warn(
                "get_cut_list() is deprecated and will be removed in a future release.",
                DeprecationWarning,
                stacklevel=2,
            )
        return self._get_cutting_list()
