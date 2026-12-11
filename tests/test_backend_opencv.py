#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2022 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""PySceneDetect scenedetect.backend.opencv Tests

This file includes unit tests for the scenedetect.backend.opencv module that implements the
VideoStreamCv2 ('opencv') backend. These tests validate behaviour specific to this backend.

For VideoStream tests that validate conformance, see test_video_stream.py.
"""

import os
from fractions import Fraction

import cv2
import pytest

from scenedetect import ContentDetector, SceneManager
from scenedetect.backends.opencv import VideoCaptureAdapter, VideoStreamCv2
from scenedetect.common import FramePosition
from scenedetect.video_stream import SeekError, VideoOpenFailure

GROUND_TRUTH_CAPTURE_ADAPTER_TEST = [1, 90, 210]
GROUND_TRUTH_CAPTURE_ADAPTER_CALLBACK_TEST = [180, 394]


def test_open_image_sequence(test_image_sequence: str):
    """Test opening an image sequence. Currently, only VideoStreamCv2 supports this."""
    sequence = VideoStreamCv2(test_image_sequence, frame_rate=25.0)
    assert sequence.is_seekable
    assert sequence.frame_size[0] > 0 and sequence.frame_size[1] > 0
    assert sequence.duration is not None
    assert sequence.frame_count == 30
    assert sequence.duration == Fraction(6, 5)
    assert sequence.read() is not False
    sequence.seek(29)
    assert sequence.read(decode=False) is not False
    assert sequence.frame_number == 0
    assert isinstance(sequence.position, FramePosition)
    assert sequence.position.timecode.seconds == Fraction(29, 25)
    with pytest.raises(SeekError):
        sequence.seek(100)


@pytest.mark.skipif(os.name != "nt", reason="Workaround only applies on Windows.")
def test_open_png_sequence_skips_ffmpeg_probe(test_image_sequence: str, monkeypatch):
    """PNG inputs must be opened with `cv2.CAP_IMAGES` on Windows because certain versions of the
    opencv-python 5.x package cause intermittent segfaults on exit.

    See https://scenedetect.com/issue/575 for details."""
    calls = []
    real_capture = cv2.VideoCapture

    def spy(*args):
        calls.append(args)
        return real_capture(*args)

    monkeypatch.setattr(cv2, "VideoCapture", spy)
    sequence = VideoStreamCv2(test_image_sequence, frame_rate=25.0)
    sequence.reset()
    assert calls == [(test_image_sequence, cv2.CAP_IMAGES)] * 2
    assert sequence.capture.getBackendName() == "CV_IMAGES"
    assert sequence.read() is not False


@pytest.mark.parametrize("backend", ["MSMF", "FFMPEG"])
@pytest.mark.parametrize("name", ["video.mp4", "100% video.mp4", "http://a/video.mp4"])
def test_zero_frame_size_is_only_rejected_with_msmf(name: str, backend: str, monkeypatch, tmp_path):
    """MSMF reports a frame size of 0x0 if there is no video stream, and reading from it hangs.
    Other backends can report 0x0 for valid videos, so they must not be rejected.

    See https://github.com/opencv/opencv/issues/31215 for details."""

    class FakeCapture:
        released = False

        def __init__(self, *args):
            pass

        def isOpened(self):
            return True

        def getBackendName(self):
            return backend

        def get(self, prop):
            return 0.0 if prop in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT) else 25.0

        def set(self, prop, value):
            return True

        def release(self):
            FakeCapture.released = True

    path = name
    if "://" not in name:
        (tmp_path / name).touch()
        path = str(tmp_path / name)
    monkeypatch.setattr(cv2, "VideoCapture", FakeCapture)
    if backend == "MSMF":
        with pytest.raises(VideoOpenFailure, match="No video stream"):
            VideoStreamCv2(path)
        assert FakeCapture.released
    else:
        assert VideoStreamCv2(path).frame_size == (0, 0)
        assert not FakeCapture.released


def test_capture_adapter(test_movie_clip: str):
    """Test that the VideoCaptureAdapter works with SceneManager."""
    cap = cv2.VideoCapture(test_movie_clip)
    assert cap.isOpened()
    adapter = VideoCaptureAdapter(cap)
    assert adapter.read() is not False

    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector())
    assert scene_manager.detect_scenes(video=adapter, duration=10.0)
    scenes = scene_manager.get_scene_list()
    assert len(scenes) == len(GROUND_TRUTH_CAPTURE_ADAPTER_TEST)
    assert [start.frame_number for (start, _) in scenes] == GROUND_TRUTH_CAPTURE_ADAPTER_TEST


def test_close_releases_capture(test_movie_clip: str):
    """`close()` must release the VideoCapture opened by the stream."""
    stream = VideoStreamCv2(test_movie_clip)
    capture = stream.capture
    assert capture.isOpened()
    stream.close()
    assert not capture.isOpened()


def test_capture_adapter_close_leaves_capture_open(test_movie_clip: str):
    """The VideoCapture wrapped by a VideoCaptureAdapter belongs to the caller, so closing the
    adapter (here by leaving a `with` block) must not release it."""
    cap = cv2.VideoCapture(test_movie_clip)
    try:
        with VideoCaptureAdapter(cap) as adapter:
            assert adapter.read() is not False
        assert cap.isOpened()
    finally:
        cap.release()


def test_capture_adapter_framerate_legacy_alias(test_movie_clip: str):
    """`framerate=` is the deprecated alias for `frame_rate=` on VideoCaptureAdapter."""
    cap = cv2.VideoCapture(test_movie_clip)
    assert cap.isOpened()
    with pytest.warns(DeprecationWarning, match="frame_rate"):
        legacy = VideoCaptureAdapter(cap, framerate=30.0)

    cap = cv2.VideoCapture(test_movie_clip)
    assert cap.isOpened()
    canonical = VideoCaptureAdapter(cap, frame_rate=30.0)
    assert canonical.frame_rate == legacy.frame_rate

    cap = cv2.VideoCapture(test_movie_clip)
    assert cap.isOpened()
    with pytest.warns(DeprecationWarning, match="frame_rate"):
        both = VideoCaptureAdapter(cap, frame_rate=30.0, framerate=24.0)
    assert both.frame_rate == canonical.frame_rate


def test_decode_failures_exposed(corrupt_video_file: str):
    """The private decode failure counters must be surfaced by the public property on both
    VideoStreamCv2 and VideoCaptureAdapter."""
    stream = VideoStreamCv2(corrupt_video_file)
    while stream.read(decode=False) is not False:
        pass
    assert stream.decode_failures == stream._decode_failures
    assert stream.decode_failures >= 0

    cap = cv2.VideoCapture(corrupt_video_file)
    assert cap.isOpened()
    adapter = VideoCaptureAdapter(cap)
    while adapter.read(decode=False) is not False:
        pass
    assert adapter.decode_failures == adapter._decode_failures
    assert adapter.decode_failures >= 0
