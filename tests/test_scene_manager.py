#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2014 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""PySceneDetect scenedetect.scene_manager Tests

This file includes unit tests for the scenedetect.scene_manager.SceneManager class,
which applies SceneDetector algorithms on VideoStream backends.
"""

import io

import cv2
import numpy as np
import pytest

from scenedetect.backends.opencv import VideoStreamCv2
from scenedetect.common import FrameTimecode, Interpolation
from scenedetect.detector import SceneDetector
from scenedetect.detectors import AdaptiveDetector, ContentDetector, HashDetector, ThresholdDetector
from scenedetect.scene_manager import SceneManager, expand_scenes_to_bounds
from scenedetect.stats_manager import StatsManager

TEST_VIDEO_START_FRAMES_ACTUAL = [150, 180, 394]


def test_scene_list(test_video_file):
    """Test SceneManager get_scene_list method with VideoStreamCv2/ContentDetector."""
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.add_detector(ContentDetector())

    video_fps = video.frame_rate
    start_time = FrameTimecode("00:00:05", video_fps)
    end_time = FrameTimecode("00:00:10", video_fps)

    assert end_time.frame_num > start_time.frame_num

    video.seek(start_time)
    sm.auto_downscale = True

    num_frames = sm.detect_scenes(video=video, end_time=end_time)

    assert num_frames == (end_time.frame_num - start_time.frame_num)

    scene_list = sm.get_scene_list()
    assert scene_list
    # Each scene is in the format (Start Timecode, End Timecode)
    assert len(scene_list[0]) == 2

    # First scene should start at start_time and last scene should end at end_time.
    assert scene_list[0][0] == start_time
    assert scene_list[-1][1] == end_time

    for i, _ in enumerate(scene_list):
        assert scene_list[i][0].frame_num < scene_list[i][1].frame_num
        if i > 0:
            # Ensure frame list is sorted (i.e. end time frame of
            # one scene is equal to the start time of the next).
            assert scene_list[i - 1][1] == scene_list[i][0]


def test_get_scene_list_start_in_scene(test_video_file):
    """Test SceneManager `get_scene_list()` method with the `start_in_scene` flag."""
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.add_detector(ContentDetector())

    video_fps = video.frame_rate
    # End time must be short enough that we won't detect any scenes.
    end_time = FrameTimecode(25, video_fps)
    sm.auto_downscale = True
    sm.detect_scenes(video=video, end_time=end_time)
    # Should be an empty list.
    assert len(sm.get_scene_list()) == 0
    # Should be a list with a single element spanning the video duration.
    scene_list = sm.get_scene_list(start_in_scene=True)
    assert len(scene_list) == 1
    assert scene_list[0][0] == 0
    assert scene_list[0][1] == end_time


# TODO: This would be more readable if the callbacks were defined within the test case, e.g.
# split up the callback function and callback lambda test cases.
class FakeCallback:
    """Fake callback used for testing. Tracks the frame numbers the callback was invoked with."""

    def __init__(self):
        self.scene_list: list[int] = []

    def get_callback_lambda(self):
        """For testing using a lambda.."""
        return lambda image, frame_num: self._callback(image, frame_num)

    def get_callback_func(self):
        """For testing using a callback function."""

        def callback(image, frame_num):
            nonlocal self
            self._callback(image, frame_num)

        return callback

    def _callback(self, image, frame_num):
        self.scene_list.append(frame_num)


def test_detect_scenes_callback(test_video_file):
    """Test SceneManager detect_scenes method with a callback function.

    Note that the API signature of the callback will undergo breaking changes in v1.0.
    """
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.add_detector(ContentDetector())

    fake_callback = FakeCallback()

    video_fps = video.frame_rate
    start_time = FrameTimecode("00:00:05", video_fps)
    end_time = FrameTimecode("00:00:15", video_fps)
    video.seek(start_time)
    sm.auto_downscale = True

    _ = sm.detect_scenes(
        video=video, end_time=end_time, callback=fake_callback.get_callback_lambda()
    )
    scene_list = sm.get_scene_list()
    assert [start for start, end in scene_list] == TEST_VIDEO_START_FRAMES_ACTUAL
    assert fake_callback.scene_list == TEST_VIDEO_START_FRAMES_ACTUAL[1:]

    # Perform same test using callback function instead of lambda.
    sm.clear()
    sm.add_detector(ContentDetector())
    fake_callback = FakeCallback()
    video.seek(start_time)

    _ = sm.detect_scenes(video=video, end_time=end_time, callback=fake_callback.get_callback_func())
    scene_list = sm.get_scene_list()
    assert [start for start, end in scene_list] == TEST_VIDEO_START_FRAMES_ACTUAL
    assert fake_callback.scene_list == TEST_VIDEO_START_FRAMES_ACTUAL[1:]


def test_detect_scenes_callback_adaptive(test_video_file):
    """Test SceneManager detect_scenes method with a callback function and a detector which
    requires frame buffering.

    Note that the API signature of the callback will undergo breaking changes in v1.0.
    """
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.add_detector(AdaptiveDetector())

    fake_callback = FakeCallback()

    video_fps = video.frame_rate
    start_time = FrameTimecode("00:00:05", video_fps)
    end_time = FrameTimecode("00:00:15", video_fps)
    video.seek(start_time)
    sm.auto_downscale = True

    _ = sm.detect_scenes(
        video=video, end_time=end_time, callback=fake_callback.get_callback_lambda()
    )
    scene_list = sm.get_scene_list()
    assert [start for start, end in scene_list] == TEST_VIDEO_START_FRAMES_ACTUAL
    assert fake_callback.scene_list == TEST_VIDEO_START_FRAMES_ACTUAL[1:]

    # Perform same test using callback function instead of lambda.
    sm.clear()
    sm.add_detector(AdaptiveDetector())
    fake_callback = FakeCallback()
    video.seek(start_time)

    _ = sm.detect_scenes(video=video, end_time=end_time, callback=fake_callback.get_callback_func())
    scene_list = sm.get_scene_list()
    assert [start for start, end in scene_list] == TEST_VIDEO_START_FRAMES_ACTUAL
    assert fake_callback.scene_list == TEST_VIDEO_START_FRAMES_ACTUAL[1:]


def test_detect_scenes_crop(test_video_file):
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.crop = (10, 10, 1900, 1000)
    sm.add_detector(ContentDetector())

    video_fps = video.frame_rate
    start_time = FrameTimecode("00:00:05", video_fps)
    end_time = FrameTimecode("00:00:15", video_fps)
    video.seek(start_time)
    sm.auto_downscale = True

    _ = sm.detect_scenes(video=video, end_time=end_time)
    scene_list = sm.get_scene_list()
    assert [start for start, _ in scene_list] == TEST_VIDEO_START_FRAMES_ACTUAL


def test_crop_invalid():
    sm = SceneManager()
    sm.crop = None  # type: ignore[assignment]
    sm.crop = (0, 0, 0, 0)
    sm.crop = (1, 1, 0, 0)
    sm.crop = (0, 0, 1, 1)
    with pytest.raises(TypeError):
        sm.crop = 1  # type: ignore[assignment]
    with pytest.raises(TypeError):
        sm.crop = (1, 1)  # type: ignore[assignment]
    with pytest.raises(TypeError):
        sm.crop = (1, 1, 1)  # type: ignore[assignment]
    with pytest.raises(ValueError):
        sm.crop = (1, 1, 1, -1)


@pytest.mark.parametrize(
    "manual,legacy_hash", [(None, False), (None, True), (1, False), (3, False)]
)
def test_detector_downscale(test_movie_clip, monkeypatch, caplog, manual, legacy_hash):
    """Hash directly from the crop unless a manual factor overrides all detectors."""
    manager = SceneManager()
    manager.crop = (7, 5, 647, 363)  # 641 x 359, fractional automatic factor.
    manager.interpolation = Interpolation.AREA
    if manual is None:
        manager.downscale = 4
        assert "ignored because auto_downscale=True" in caplog.text
    else:
        manager.auto_downscale = False
        manager.downscale = manual
    manager.add_detector(ContentDetector())
    detector = HashDetector()
    if legacy_hash:
        detector.downscale = None
    manager.add_detector(detector)
    manager.add_detector(ThresholdDetector())

    resize = cv2.resize
    scaled = []
    hash_inputs = []

    def track_resize(src, dsize, *args, **kwargs):
        result = resize(src, dsize, *args, **kwargs)
        if src.ndim == 3:
            scaled.append(result)
        else:
            hash_inputs.append(src)
        return result

    monkeypatch.setattr(cv2, "resize", track_resize)
    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        assert manager.detect_scenes(video, duration=3) == 3

    assert len(scaled) == (0 if manual == 1 else 3)
    assert len(hash_inputs) == 3
    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        for index, gray in enumerate(hash_inputs):
            frame = video.read()
            assert isinstance(frame, np.ndarray)
            crop = frame[5:364, 7:648]
            factor = manual or (641 / 256)
            size = (round(641 / factor), round(359 / factor))
            expected = resize(crop, size, interpolation=cv2.INTER_AREA)
            if factor > 1:
                np.testing.assert_array_equal(scaled[index], expected)
            source = crop if manual is None and not legacy_hash else expected
            np.testing.assert_array_equal(gray, cv2.cvtColor(source, cv2.COLOR_BGR2GRAY))


@pytest.mark.parametrize(
    "split, frame_skip, expected",
    [(False, 0, [84, 167]), (True, 0, [84, 167]), (False, 3, [86, 170])],
)
def test_threshold_downscale_callbacks(test_fades_clip, split, frame_skip, expected):
    """Cut images can precede the fade-in, fall between samples or come from a prior call."""
    manager = SceneManager()
    threshold = ThresholdDetector()
    threshold.downscale = 1
    manager.add_detector(threshold)
    manager.add_detector(ContentDetector())
    events = []
    with VideoStreamCv2(test_fades_clip) as video:
        if split:
            manager.detect_scenes(video, duration=88)
        manager.detect_scenes(
            video,
            frame_skip=frame_skip,
            callback=lambda frame, tc: events.append((tc.frame_num, frame)),
        )
        assert [start.frame_num for start, _ in manager.get_scene_list()[1:]] == expected
        assert [index for index, _ in events] == expected
        for index, frame in events:
            video.seek(index)
            np.testing.assert_array_equal(frame, video.read())


def test_long_fade_callbacks(test_fades_clip):
    """Retain biased splits through 72-frame fades and the last fade-out until post_process."""
    manager = SceneManager()
    threshold = ThresholdDetector(threshold=243, fade_bias=-0.5, add_final_scene=True)
    threshold.downscale = 2
    manager.add_detector(ContentDetector())
    manager.add_detector(threshold)
    events = []
    with VideoStreamCv2(test_fades_clip) as video:
        video.seek(40)
        manager.detect_scenes(
            video, callback=lambda frame, tc: events.append((tc.frame_num, frame))
        )
        assert [index for index, _ in events] == [66, 149, 215]
        for index, frame in events:
            video.seek(index)
            original = video.read()
            assert isinstance(original, np.ndarray)
            np.testing.assert_array_equal(frame, cv2.resize(original, (240, 160)))


def test_threshold_downscale_stats(test_movie_clip):
    """A manual override must not reuse brightness from a different scale or change CSV keys."""
    stats = StatsManager()
    manager = SceneManager(stats)
    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        frame = video.read()
        assert isinstance(frame, np.ndarray)
        expected = np.mean(cv2.resize(frame, (320, 136)))
        assert expected != np.mean(frame)
        for manual, mean in [(None, np.mean(frame)), (4, expected), (1, np.mean(frame))]:
            manager.clear()
            detector = ThresholdDetector()
            detector.downscale = 1
            manager.add_detector(detector)
            if manual is not None:
                manager.auto_downscale = False
                manager.downscale = manual
            video.seek(1199)
            manager.detect_scenes(video, duration=1)
            assert stats.get_metrics(1199, ["average_rgb"]) == [mean]
            assert detector.downscale == 1
    csv = io.StringIO()
    stats.save_to_csv(csv)
    assert csv.getvalue().splitlines()[0] == "Frame Number,Timecode,average_rgb"


@pytest.mark.parametrize(
    "detector_type, key", [(ContentDetector, "content_val"), (ThresholdDetector, "average_rgb")]
)
@pytest.mark.parametrize("factors", [(1, 2), (2, 1)])
def test_conflicting_downscale_stats(test_movie_clip, detector_type, key, factors):
    """Reject ambiguous columns before decoding, in either order. Manual overrides unify scales."""
    stats = StatsManager()
    manager = SceneManager(stats)
    for factor in factors:
        detector = detector_type()
        manager.add_detector(detector)
        detector.downscale = factor
    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        with pytest.raises(ValueError, match=rf"{key}.*downscale"):
            manager.detect_scenes(video, duration=2)
        assert video.frame_number == 1199
        assert not stats.to_dict()
        manager.auto_downscale = False
        manager.downscale = 4
        assert manager.detect_scenes(video, duration=2) == 2
        assert stats.metrics_exist(1200, [key])


def test_callback_mutation_does_not_affect_other_scales(test_movie_clip):
    """A callback on the native image must not alter the source of a later resize."""
    stats = StatsManager()
    manager = SceneManager(stats)
    manager.add_detector(HashDetector(threshold=0, min_scene_len=0))
    threshold = ThresholdDetector()
    threshold.downscale = 2
    manager.add_detector(threshold)
    callbacks = []

    def clear_image(frame, tc):
        callbacks.append(tc.frame_num)
        frame.fill(0)

    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        manager.detect_scenes(video, duration=2, callback=clear_image)
        assert callbacks == [1200]
        video.seek(1200)
        original = video.read()
        assert isinstance(original, np.ndarray)
        expected = np.mean(cv2.resize(original, (640, 272)))
        assert expected > 0
        assert stats.get_metrics(1200, ["average_rgb"]) == [expected]


def test_detector_subclasses(test_movie_clip):
    """Honor keyword-only hash overrides and independent metrics before average_rgb."""

    class KeywordHash(HashDetector):
        @staticmethod
        def hash_frame(*, frame_img, hash_size, factor):
            return HashDetector.hash_frame(frame_img=frame_img, hash_size=hash_size, factor=factor)

    class ExtraMetricThreshold(ThresholdDetector):
        def get_metrics(self):
            return ["extra", *super().get_metrics()]

    stats = StatsManager()
    stats.set_metrics(1199, {"extra": -1})
    manager = SceneManager(stats)
    detector = KeywordHash()
    manager.add_detector(detector)
    manager.add_detector(ExtraMetricThreshold())
    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        manager.detect_scenes(video, duration=2)
        assert stats.metrics_exist(1200, detector.get_metrics())
        video.seek(1199)
        original = video.read()
        assert isinstance(original, np.ndarray)
        expected = np.mean(cv2.resize(original, (256, 109)))
        assert stats.get_metrics(1199, ["extra", "average_rgb"]) == [-1, expected]


def test_legacy_detector_downscale(test_movie_clip):
    """A detector predating SceneDetector.downscale still receives the automatic scale."""

    class LegacyDetector:
        event_buffer_length = 0

        def process_frame(self, timecode, frame_img):
            return []

        def post_process(self, timecode):
            return [timecode]

    manager = SceneManager()
    manager.add_detector(LegacyDetector())  # type: ignore[arg-type]
    frames = []
    with VideoStreamCv2(test_movie_clip) as video:
        video.seek(1199)
        manager.detect_scenes(video, duration=2, callback=lambda frame, tc: frames.append(frame))
        assert len(frames) == 1
        video.seek(1200)
        original = video.read()
        assert isinstance(original, np.ndarray)
        np.testing.assert_array_equal(frames[0], cv2.resize(original, (256, 109)))


def test_shared_downscale_callbacks(test_movie_clip, monkeypatch):
    """Share matching automatic and explicit scales, including delayed callback frames."""

    class DelayedDetector(SceneDetector):
        previous = None

        @property
        def event_buffer_length(self):
            return 1

        def process_frame(self, timecode, frame_img):
            previous = self.previous
            self.previous = timecode
            return [previous] if previous is not None else []

    manager = SceneManager()
    manager.crop = (0, 0, 511, 299)  # Automatic factor is exactly 2.
    for factor in (None, 3, 2, 1, 3):
        detector = DelayedDetector()
        detector.downscale = factor
        manager.add_detector(detector)

    resize = cv2.resize
    calls = []

    def track_resize(src, dsize, *args, **kwargs):
        calls.append(dsize)
        return resize(src, dsize, *args, **kwargs)

    monkeypatch.setattr(cv2, "resize", track_resize)
    events = []

    def callback(frame, timecode):
        events.append((frame, timecode.frame_num))

    with VideoStreamCv2(test_movie_clip) as video:
        manager.detect_scenes(video, duration=1)
        manager.detect_scenes(video, duration=2, callback=callback)

    assert calls == [(256, 150), (171, 100)] * 3
    assert [timecode for _, timecode in events] == [0] * 5 + [1] * 5
    for start in (0, 5):
        auto, third, half, native, other_third = [frame for frame, _ in events[start : start + 5]]
        assert auto is half
        assert third is other_third
        assert native.shape == (300, 512, 3)
        np.testing.assert_array_equal(auto, resize(native, (256, 150)))
        np.testing.assert_array_equal(third, resize(native, (171, 100)))
    assert events[0][0] is not events[5][0]


@pytest.mark.parametrize("invalid", [0, -1, 1.5, True])
def test_invalid_detector_downscale(test_video_file, invalid):
    detector = ContentDetector()
    detector.downscale = invalid
    manager = SceneManager()
    manager.add_detector(detector)
    with VideoStreamCv2(test_video_file) as video, pytest.raises(ValueError, match="downscale"):
        manager.detect_scenes(video, duration=1)


def test_expand_scenes_to_bounds_two_scenes():
    """Scenes detected inside a sub-window should be extended outward."""
    fps = 10.0
    t0 = FrameTimecode(0, fps)
    t130 = FrameTimecode(130, fps)
    t150 = FrameTimecode(150, fps)
    t170 = FrameTimecode(170, fps)
    t300 = FrameTimecode(300, fps)

    scenes = [(t130, t150), (t150, t170)]
    expanded = expand_scenes_to_bounds(scenes, start=t0, end=t300)

    assert expanded == [(t0, t150), (t150, t300)]


def test_expand_scenes_to_bounds_empty():
    """Empty scene lists pass through unchanged."""
    fps = 10.0
    assert expand_scenes_to_bounds([], FrameTimecode(0, fps), FrameTimecode(100, fps)) == []


def test_expand_scenes_to_bounds_single_scene():
    """A single scene gets both endpoints extended."""
    fps = 10.0
    t0 = FrameTimecode(0, fps)
    t130 = FrameTimecode(130, fps)
    t170 = FrameTimecode(170, fps)
    t300 = FrameTimecode(300, fps)

    scenes = [(t130, t170)]
    expanded = expand_scenes_to_bounds(scenes, start=t0, end=t300)

    assert expanded == [(t0, t300)]


def test_expand_scenes_to_bounds_does_not_mutate_input():
    """The input scene list must not be modified in place."""
    fps = 10.0
    t0 = FrameTimecode(0, fps)
    t130 = FrameTimecode(130, fps)
    t150 = FrameTimecode(150, fps)
    t170 = FrameTimecode(170, fps)
    t300 = FrameTimecode(300, fps)

    scenes = [(t130, t150), (t150, t170)]
    original = list(scenes)
    expand_scenes_to_bounds(scenes, start=t0, end=t300)

    assert scenes == original


def _write_blank_video(path: str, width: int, height: int, num_frames: int = 3) -> None:
    writer = cv2.VideoWriter(path, cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (width, height))
    for _ in range(num_frames):
        writer.write(np.zeros((height, width, 3), dtype=np.uint8))
    writer.release()


@pytest.mark.parametrize(
    "crop,warns",
    [
        # Bounds are inclusive, so these all lie inside of a 64x48 frame.
        ((0, 0, 63, 47), False),
        ((0, 24, 63, 47), False),
        ((10, 10, 20, 20), False),
        # One pixel past the right or bottom edge.
        ((0, 0, 64, 47), True),
        ((0, 0, 63, 48), True),
    ],
)
def test_crop_boundary_warning(tmp_path, caplog, crop, warns):
    """The warning about a crop ending outside of the video must use the inclusive bounds."""
    path = str(tmp_path / "blank.avi")
    _write_blank_video(path, 64, 48)
    video = VideoStreamCv2(path)
    sm = SceneManager()
    sm.crop = crop
    sm.add_detector(ContentDetector())
    with caplog.at_level("WARNING", logger="pyscenedetect"):
        sm.detect_scenes(video=video)
    assert any("crop ends outside" in r.getMessage() for r in caplog.records) == warns
