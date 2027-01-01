#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2025 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""Tests for scenedetect.output module."""

import json
import logging
import os
import typing as ty
from fractions import Fraction
from io import StringIO
from pathlib import Path
from threading import Thread
from unittest.mock import Mock
from xml.etree import ElementTree

import cv2
import numpy as np
import pytest

from scenedetect import (
    ContentDetector,
    FrameTimecode,
    SceneManager,
    VideoStreamCv2,
    open_video,
    save_images,
)
from scenedetect.output import (
    SceneMetadata,
    VideoMetadata,
    _edl_timecode,
    _escape_ffmetadata,
    _open_output_file,
    _parse_edl_start_timecode,
    default_formatter,
    is_ffmpeg_available,
    split_video_ffmpeg,
    write_scene_list,
    write_scene_list_edl,
    write_scene_list_fcp7,
    write_scene_list_fcpx,
    write_scene_list_ffmetadata,
    write_scene_list_html,
    write_scene_list_otio,
)
from scenedetect.video_stream import VideoStream

FFMPEG_ARGS = (
    "-vf crop=128:128:0:0 -map 0:v:0 -c:v libx264 -preset ultrafast -qp 0 -tune zerolatency"
)
"""Only encodes a small crop of the frame and tuned for performance to speed up tests."""


@pytest.mark.skipif(condition=not is_ffmpeg_available(), reason="ffmpeg is not available")
def test_split_video_ffmpeg_default(tmp_path, test_movie_clip, caplog):
    caplog.set_level(logging.INFO, logger="pyscenedetect")
    video = open_video(test_movie_clip)
    # Extract three hard-coded scenes for testing, each 30 frames.
    scenes = [
        (video.base_timecode + 30, video.base_timecode + 60),
        (video.base_timecode + 60, video.base_timecode + 90),
        (video.base_timecode + 90, video.base_timecode + 120),
    ]
    assert (
        split_video_ffmpeg(test_movie_clip, scenes, output_dir=tmp_path, arg_override=FFMPEG_ARGS)
        == 0
    )
    # The default filename format should be VIDEO_NAME-Scene-SCENE_NUMBER.mp4.
    video_name = Path(test_movie_clip).stem
    entries = sorted(tmp_path.glob(f"{video_name}-Scene-*"))
    assert len(entries) == len(scenes)
    # The log should show the output folder, not the filename template.
    assert f"Output folder:\n  {tmp_path}" in caplog.text


@pytest.mark.skipif(condition=not is_ffmpeg_available(), reason="ffmpeg is not available")
def test_split_video_ffmpeg_formatter(tmp_path, test_movie_clip):
    video = open_video(test_movie_clip)
    # Extract three hard-coded scenes for testing, each 30 frames.
    scenes = [
        (video.base_timecode + 30, video.base_timecode + 60),
        (video.base_timecode + 60, video.base_timecode + 90),
        (video.base_timecode + 90, video.base_timecode + 120),
    ]

    # Custom filename formatter:
    def name_formatter(video: VideoMetadata, scene: SceneMetadata):
        return "abc" + video.name + "-123-" + str(scene.index) + ".mp4"

    assert (
        split_video_ffmpeg(
            test_movie_clip,
            scenes,
            output_dir=tmp_path,
            arg_override=FFMPEG_ARGS,
            formatter=name_formatter,
        )
        == 0
    )
    video_name = Path(test_movie_clip).stem
    entries = sorted(tmp_path.glob(f"abc{video_name}-123-*"))
    assert len(entries) == len(scenes)


@pytest.mark.parametrize(
    ("arg_override", "expected"),
    [
        ("", []),
        (" ", []),
        ("    ", []),
        ("-c:v libx264  -crf 30", ["-c:v", "libx264", "-crf", "30"]),
        (" -c:v libx264 -crf 30", ["-c:v", "libx264", "-crf", "30"]),
        ("-c:v libx264 -crf 30 ", ["-c:v", "libx264", "-crf", "30"]),
        ("   -c:v libx264   -crf 30   ", ["-c:v", "libx264", "-crf", "30"]),
        ("-metadata title=a\u3000b", ["-metadata", "title=a\u3000b"]),
    ],
)
def test_split_video_ffmpeg_arg_override_whitespace(tmp_path, monkeypatch, arg_override, expected):
    calls = []
    monkeypatch.setattr(
        "scenedetect.output.video.invoke_command", lambda call: calls.append(call) or 0
    )
    scenes = [(FrameTimecode(0, 30.0), FrameTimecode(30, 30.0))]

    assert (
        split_video_ffmpeg("video.mp4", scenes, output_dir=tmp_path, arg_override=arg_override) == 0
    )

    assert len(calls) == 1
    duration_index = calls[0].index("-t")
    assert calls[0][duration_index + 2 : -2] == expected
    assert calls[0][-2:] == ["-sn", str(tmp_path / "video-Scene-001.mp4")]


# TODO: Add tests for `split_video_mkvmerge`.


def test_save_images(test_video_file, tmp_path: Path):
    """Test scenedetect.scene_manager.save_images function."""
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.add_detector(ContentDetector())

    image_name_glob = "scenedetect.tempfile.*.jpg"
    image_name_template = (
        "scenedetect.tempfile.$SCENE_NUMBER.$IMAGE_NUMBER.$FRAME_NUMBER.$TIMESTAMP_MS.$TIMECODE"
    )

    video_fps = video.frame_rate
    scene_list = [
        (FrameTimecode(start, video_fps), FrameTimecode(end, video_fps))
        for start, end in [(0, 100), (200, 300), (300, 400)]
    ]

    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        num_images=3,
        image_extension="jpg",
        image_name_template=image_name_template,
        threading=False,
    )

    # Ensure images got created, and the proper number got created.
    total_images = 0
    for scene_number in image_filenames:
        for path in image_filenames[scene_number]:
            assert tmp_path.joinpath(path).exists(), f"expected {path} to exist"
            total_images += 1

    assert total_images == len([path for path in tmp_path.glob(image_name_glob)])


def test_save_images_singlethreaded(test_video_file, tmp_path: Path):
    """Test scenedetect.scene_manager.save_images function."""
    video = VideoStreamCv2(test_video_file)
    sm = SceneManager()
    sm.add_detector(ContentDetector())

    image_name_glob = "scenedetect.tempfile.*.jpg"
    image_name_template = (
        "scenedetect.tempfile.$SCENE_NUMBER.$IMAGE_NUMBER.$FRAME_NUMBER.$TIMESTAMP_MS.$TIMECODE"
    )

    video_fps = video.frame_rate
    scene_list = [
        (FrameTimecode(start, video_fps), FrameTimecode(end, video_fps))
        for start, end in [(0, 100), (200, 300), (300, 400)]
    ]

    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        num_images=3,
        image_extension="jpg",
        image_name_template=image_name_template,
        threading=True,
    )

    # Ensure images got created, and the proper number got created.
    total_images = 0
    for scene_number in image_filenames:
        for path in image_filenames[scene_number]:
            assert tmp_path.joinpath(path).exists(), f"expected {path} to exist"
            total_images += 1

    assert total_images == len([path for path in tmp_path.glob(image_name_glob)])


@pytest.mark.parametrize("threading", [False, True])
@pytest.mark.parametrize(
    "resize, expected_shapes",
    [
        ({"width": 80}, [(40, 80), (60, 80)]),
        ({"height": 60}, [(60, 120), (60, 80)]),
    ],
)
def test_save_images_resizes_each_frame(tmp_path: Path, threading, resize, expected_shapes):
    video = Mock(spec=VideoStream)
    video.name = "variable-resolution"
    video.aspect_ratio = 1.0
    video.read.side_effect = [
        np.zeros((80, 160, 3), dtype=np.uint8),
        np.zeros((120, 160, 3), dtype=np.uint8),
    ]
    scenes = [(FrameTimecode(0, 10.0), FrameTimecode(2, 10.0))]

    filenames = save_images(
        scenes,
        video,
        num_images=2,
        image_extension="png",
        output_dir=tmp_path,
        threading=threading,
        **resize,
    )

    shapes = []
    for filename in filenames[0]:
        data = np.fromfile(tmp_path / filename, dtype=np.uint8)
        image = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
        assert image is not None, f"Could not decode {filename}"
        shapes.append(image.shape[:2])
    assert shapes == expected_shapes


def test_save_images_write_error_does_not_hang(tmp_path: Path):
    """A failed write must be raised when more images are pending than the save queue can hold."""
    video = Mock(spec=VideoStream)
    video.name = "write-error"
    video.aspect_ratio = 1.0
    video.read.return_value = np.zeros((8, 8, 3), dtype=np.uint8)
    scenes = [(FrameTimecode(0, 10.0), FrameTimecode(10, 10.0))]
    # A directory at the path of the first image makes writing it fail on all platforms.
    (tmp_path / "01.png").mkdir()
    errors = []

    def run():
        try:
            save_images(
                scenes,
                video,
                num_images=6,
                image_extension="png",
                image_name_template="$IMAGE_NUMBER",
                output_dir=tmp_path,
            )
        except OSError as ex:
            errors.append(ex)

    # Use a daemon thread so a deadlock fails this test instead of hanging the test suite.
    thread = Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive(), "save_images did not return after a failed write"
    assert len(errors) == 1


@pytest.mark.parametrize("frame_margin", [1, 0.1, "0.1s", "00:00:00.100"])
def test_save_images_frame_margin_accepts_time_values(
    test_video_file, tmp_path: Path, frame_margin
):
    """save_images() should accept frame counts (int), seconds (float), and timecode strings."""
    video = VideoStreamCv2(test_video_file)
    video_fps = video.frame_rate
    scene_list = [
        (FrameTimecode(start, video_fps), FrameTimecode(end, video_fps))
        for start, end in [(0, 100), (200, 300)]
    ]
    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        num_images=3,
        image_extension="jpg",
        image_name_template="scenedetect.tempfile.$SCENE_NUMBER.$IMAGE_NUMBER",
        frame_margin=frame_margin,
    )
    for paths in image_filenames.values():
        for path in paths:
            assert tmp_path.joinpath(path).exists()


@pytest.mark.parametrize(("frame_margin", "expected"), [(0, [0, 50, 99]), (1, [1, 50, 98])])
def test_save_images_frame_margin_stays_in_scene(
    test_video_file, tmp_path: Path, frame_margin, expected
):
    """Scene end times are exclusive, so `frame_margin` must be applied from the last frame of the
    scene rather than from the first frame of the next one."""
    video = VideoStreamCv2(test_video_file)
    video_fps = video.frame_rate
    scene_list = [
        (FrameTimecode(start, video_fps), FrameTimecode(end, video_fps))
        for start, end in [(0, 100), (100, 200)]
    ]
    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        num_images=3,
        image_name_template="$SCENE_NUMBER.$IMAGE_NUMBER.$FRAME_NUMBER",
        frame_margin=frame_margin,
    )
    frames = [[int(Path(path).stem.split(".")[-1]) for path in image_filenames[i]] for i in (0, 1)]
    assert frames == [expected, [frame + 100 for frame in expected]]


def test_save_images_single_frame_scene_stays_in_scene(test_video_file, tmp_path: Path):
    """The image for a one-frame scene must be that frame, not the first frame of the next scene."""
    video = VideoStreamCv2(test_video_file)
    scene_list = [(FrameTimecode(11, video.frame_rate), FrameTimecode(12, video.frame_rate))]
    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        num_images=1,
        image_name_template="$SCENE_NUMBER.$FRAME_NUMBER",
    )
    assert image_filenames == {0: ["001.11.jpg"]}


def test_save_images_sub_frame_scene_stays_in_scene(test_video_file, tmp_path: Path):
    """A scene shorter than one frame (e.g. with VFR timestamps) must not yield an image from
    before the scene starts."""
    video = VideoStreamCv2(test_video_file)
    start = FrameTimecode(0.5, video.frame_rate)
    end = FrameTimecode(0.51, video.frame_rate)
    image_filenames = save_images(
        scene_list=[(start, end)],
        output_dir=tmp_path,
        video=video,
        num_images=1,
        image_name_template="$SCENE_NUMBER.$FRAME_NUMBER",
    )
    assert image_filenames == {0: [f"001.{start.frame_num}.jpg"]}


def test_save_images_rejects_negative_margin(test_video_file, tmp_path: Path):
    video = VideoStreamCv2(test_video_file)
    scene_list = [(FrameTimecode(0, video.frame_rate), FrameTimecode(10, video.frame_rate))]
    with pytest.raises(ValueError):
        save_images(scene_list=scene_list, output_dir=tmp_path, video=video, frame_margin=-1)


# TODO: Test other functionality against zero width scenes.
def test_save_images_zero_width_scene(test_video_file, tmp_path: Path):
    """Test scenedetect.scene_manager.save_images guards against zero width scenes."""
    video = VideoStreamCv2(test_video_file)
    image_name_glob = "scenedetect.tempfile.*.jpg"
    image_name_template = "scenedetect.tempfile.$SCENE_NUMBER.$IMAGE_NUMBER"

    video_fps = video.frame_rate
    scene_list = [
        (FrameTimecode(start, video_fps), FrameTimecode(end, video_fps))
        for start, end in [(0, 0), (1, 1), (2, 3)]
    ]
    NUM_IMAGES = 10
    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        num_images=10,
        image_extension="jpg",
        image_name_template=image_name_template,
    )
    assert len(image_filenames) == 3
    assert all(len(image_filenames[scene]) == NUM_IMAGES for scene in image_filenames)
    total_images = 0
    for scene_number in image_filenames:
        for path in image_filenames[scene_number]:
            assert tmp_path.joinpath(path).exists(), f"expected {path} to exist"
            total_images += 1

    assert total_images == len([path for path in tmp_path.glob(image_name_glob)])


@pytest.mark.parametrize("threading", [True, False])
@pytest.mark.parametrize(
    "interval,min_images,max_images,expected",
    [
        # Scenes are 100, 10, and 60 frames long: floor(length / 25) + 1 images each.
        (25, 1, None, [5, 1, 3]),
        ("25", 1, None, [5, 1, 3]),
        (25, 2, 4, [4, 2, 3]),
        # 1 second is 29.97 frames.
        ("1s", 1, None, [4, 1, 3]),
        (1.0, 1, None, [4, 1, 3]),
    ],
)
def test_save_images_interval(
    test_video_file, tmp_path: Path, threading, interval, min_images, max_images, expected
):
    """With `interval`, the number of images saved for each scene depends on its length."""
    video = VideoStreamCv2(test_video_file)
    video_fps = video.frame_rate
    scene_list = [
        (FrameTimecode(start, video_fps), FrameTimecode(end, video_fps))
        for start, end in [(0, 100), (200, 210), (300, 360)]
    ]
    image_filenames = save_images(
        scene_list=scene_list,
        output_dir=tmp_path,
        video=video,
        interval=interval,
        min_images=min_images,
        max_images=max_images,
        image_name_template="scenedetect.tempfile.$SCENE_NUMBER.$IMAGE_NUMBER",
        threading=threading,
    )
    assert [len(image_filenames[scene]) for scene in sorted(image_filenames)] == expected
    for paths in image_filenames.values():
        for path in paths:
            assert tmp_path.joinpath(path).exists(), f"expected {path} to exist"
    assert sum(expected) == len(list(tmp_path.glob("scenedetect.tempfile.*.jpg")))


@pytest.mark.parametrize(
    "kwargs,error",
    [
        ({"num_images": 3, "interval": 25}, "num_images and interval cannot both be set"),
        ({"interval": 0}, "interval must be greater than 0"),
        ({"interval": "0s"}, "interval must be greater than 0"),
        ({"interval": 25, "min_images": 0}, "min_images must be greater than 0"),
        (
            {"interval": 25, "min_images": 3, "max_images": 2},
            "max_images must be greater than or equal to min_images",
        ),
        (
            {"num_images": 3, "max_images": 2},
            "min_images and max_images can only be used with interval",
        ),
        ({"min_images": 2}, "min_images and max_images can only be used with interval"),
    ],
)
def test_save_images_interval_rejects_invalid_arguments(
    test_video_file, tmp_path: Path, kwargs, error
):
    video = VideoStreamCv2(test_video_file)
    scene_list = [(FrameTimecode(0, video.frame_rate), FrameTimecode(10, video.frame_rate))]
    with pytest.raises(ValueError, match=error):
        save_images(scene_list=scene_list, output_dir=tmp_path, video=video, **kwargs)


#
# Scene-list export API (EDL / FCPXML / FCP7 xmeml / OTIO)
#
# These tests construct small synthetic scene lists so they do not require video
# decoding and stay fast. They assert the structural invariants each format must
# hold (e.g. rational time strings for FCPXML, `file://` URIs for xmeml, OTIO
# Clip.2 count matching scene count).

_FPS_NTSC = Fraction(24000, 1001)
_FPS_CFR = Fraction(30, 1)


def _fake_scenes(fps: Fraction, frames):
    return [(FrameTimecode(start, fps=fps), FrameTimecode(end, fps=fps)) for start, end in frames]


_OUTPUT_TARGET_KINDS = ("file_handle", "str", "path", "bytes")


def _make_output_target(
    tmp_path: Path, target_kind: str, filename: str
) -> tuple[ty.Any, ty.Callable[[], str]]:
    """Create one supported output target and a function that reads its text."""
    output_path = tmp_path / filename
    if target_kind == "file_handle":
        output_file = StringIO(newline="")
        return output_file, output_file.getvalue
    if target_kind == "str":
        output_target = str(output_path)
    elif target_kind == "bytes":
        output_target = os.fsencode(output_path)
    else:
        assert target_kind == "path"
        output_target = output_path
    return output_target, lambda: output_path.read_bytes().decode("utf-8")


def test_open_output_file_does_not_create_file_on_error(tmp_path: Path):
    """Verify that the decorator does not create a destination when output generation fails."""

    @_open_output_file("TEST")
    def failing_writer(output_file: ty.Any):
        output_file.write("partial output")
        raise RuntimeError("generation failed")

    output_path = tmp_path / "output.txt"
    with pytest.raises(RuntimeError, match="generation failed"):
        failing_writer(output_path)
    assert not output_path.exists()


def test_open_output_file_preserves_existing_file_on_error(tmp_path: Path):
    """The decorator does not clobber an existing destination when output generation fails."""

    @_open_output_file("TEST")
    def failing_writer(output_file: ty.Any):
        output_file.write("partial output")
        raise RuntimeError("generation failed")

    output_path = tmp_path / "output.txt"
    output_path.write_text("existing contents", encoding="utf-8")
    with pytest.raises(RuntimeError, match="generation failed"):
        failing_writer(output_path)
    assert output_path.read_text(encoding="utf-8") == "existing contents"


def test_open_output_file_missing_target_raises_type_error():
    """Omitting the output target raises the usual missing-argument TypeError, not KeyError."""
    with pytest.raises(TypeError, match="output_csv_file"):
        write_scene_list(scene_list=[])  # type: ignore[call-arg]


@pytest.mark.parametrize("target_kind", _OUTPUT_TARGET_KINDS)
def test_write_scene_list_output_target(tmp_path: Path, target_kind: str):
    """CSV output accepts a file handle, string, Path, or bytes path."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    output_target, read_output = _make_output_target(tmp_path, target_kind, "scenes.csv")
    write_scene_list(output_target, scenes, include_cut_list=False)
    text = read_output()
    assert "Scene Number" in text
    assert "00:00:00.000" in text
    assert "\r\n" not in text


def test_write_scene_list_rejects_invalid_output_target():
    """The shared output decorator rejects objects that are neither paths nor writable files."""
    scenes = [(FrameTimecode(0, 24.0), FrameTimecode(24, 24.0))]
    with pytest.raises(TypeError, match="output_csv_file"):
        write_scene_list(ty.cast(ty.Any, object()), scenes)


def test_write_scene_list_cut_list_row_without_cut_list():
    """The cut list row is labelled whether the cut list is passed in or derived from the scenes."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60), (60, 90)])
    derived, explicit = StringIO(), StringIO()
    write_scene_list(derived, scenes)
    write_scene_list(explicit, scenes, cut_list=[scenes[1][0], scenes[2][0]])
    assert derived.getvalue().splitlines()[0] == "Timecode List:,00:00:01.000,00:00:02.000"
    assert derived.getvalue() == explicit.getvalue()


def test_write_scene_list_edl(tmp_path: Path):
    """EDL output has title header, FCM line, and one event per scene in CMX 3600 format."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, scenes, title="my-clip", reel="AX")

    content = output_path.read_text()
    assert "TITLE: my-clip" in content
    assert "FCM: NON-DROP FRAME" in content
    assert "001  AX V     C        00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00" in content
    assert "002  AX V     C        00:00:01:00 00:00:02:00 00:00:01:00 00:00:02:00" in content


@pytest.mark.parametrize("target_kind", _OUTPUT_TARGET_KINDS)
def test_write_scene_list_edl_output_target(tmp_path: Path, target_kind: str):
    """EDL output accepts a file handle, string, Path, or bytes path."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_target, read_output = _make_output_target(tmp_path, target_kind, "scenes.edl")
    write_scene_list_edl(output_target, scenes, title="Tést")
    text = read_output()
    assert "TITLE: Tést" in text
    assert "\r\n" not in text


def test_write_scene_list_edl_with_start_timecode_smpte(tmp_path: Path):
    """`start_timecode` shifts every event by the supplied SMPTE offset (source + record)."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, scenes, start_timecode="01:00:00:00")

    content = output_path.read_text()
    assert "001  AX V     C        01:00:00:00 01:00:01:00 01:00:00:00 01:00:01:00" in content
    assert "002  AX V     C        01:00:01:00 01:00:02:00 01:00:01:00 01:00:02:00" in content


def test_write_scene_list_edl_with_start_timecode_digits(tmp_path: Path):
    """8-digit form (numpad-friendly) yields the same output as the colon-separated form."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    smpte_path = tmp_path / "smpte.edl"
    digits_path = tmp_path / "digits.edl"
    write_scene_list_edl(smpte_path, scenes, start_timecode="01:00:00:00")
    write_scene_list_edl(digits_path, scenes, start_timecode="01000000")

    assert smpte_path.read_text() == digits_path.read_text()


def test_write_scene_list_edl_with_start_timecode_subsecond(tmp_path: Path):
    """A sub-second frame offset (FF component) is added to every event."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, scenes, start_timecode="00:00:00:15")

    content = output_path.read_text()
    assert "001  AX V     C        00:00:00:15 00:00:01:15 00:00:00:15 00:00:01:15" in content


def test_write_scene_list_edl_default_no_offset(tmp_path: Path):
    """Omitting `start_timecode` (or passing ``None``/empty) preserves the existing baseline."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    baseline = tmp_path / "baseline.edl"
    explicit_none = tmp_path / "none.edl"
    explicit_empty = tmp_path / "empty.edl"
    write_scene_list_edl(baseline, scenes)
    write_scene_list_edl(explicit_none, scenes, start_timecode=None)
    write_scene_list_edl(explicit_empty, scenes, start_timecode="   ")

    assert baseline.read_text() == explicit_none.read_text() == explicit_empty.read_text()


@pytest.mark.parametrize(
    "bad_value",
    [
        "bogus",
        "00:00:00",  # 3 segments, not 4
        "00:00:00:00:00",  # 5 segments
        "1234567",  # 7 digits
        "123456789",  # 9 digits
        "ab:cd:ef:gh",  # non-numeric
    ],
)
def test_write_scene_list_edl_with_start_timecode_invalid_format(tmp_path: Path, bad_value: str):
    """Malformed start timecodes raise ValueError before writing."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "scenes.edl"
    output_path.write_text("existing output", encoding="utf-8")
    with pytest.raises(ValueError):
        write_scene_list_edl(output_path, scenes, start_timecode=bad_value)
    assert output_path.read_text(encoding="utf-8") == "existing output"


def test_write_scene_list_edl_timecode_wraps_at_midnight(tmp_path: Path):
    """Timecode is 24-hour, so an event that runs past 23:59:59:FF wraps back to 00:00:00:00
    instead of writing an invalid hour of 24 or more."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, scenes, start_timecode="23:59:59:00")
    assert "001  AX V     C        23:59:59:00 00:00:00:00 23:59:59:00 00:00:00:00" in (
        output_path.read_text()
    )


@pytest.mark.parametrize(
    "bad_value",
    [
        "00:60:00:00",  # MM=60
        "00:00:60:00",  # SS=60
        "00:00:00:99",  # FF beyond ceil(30 fps)
        "24:00:00:00",  # HH=24 (timecode is 24-hour)
    ],
)
def test_write_scene_list_edl_with_start_timecode_out_of_range(tmp_path: Path, bad_value: str):
    """Out-of-range SMPTE components raise ValueError."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    with pytest.raises(ValueError):
        write_scene_list_edl(tmp_path / "scenes.edl", scenes, start_timecode=bad_value)


@pytest.mark.parametrize(
    "fps,frames,expected",
    [
        # 23.976: a hard cut every 7200 frames is exactly every 5 minutes of NDF timecode (#593).
        (Fraction(24000, 1001), [(0, 7200), (7200, 14400)], ["00:05:00:00", "00:10:00:00"]),
        (Fraction(30000, 1001), [(0, 108000)], ["01:00:00:00"]),
        (Fraction(60000, 1001), [(0, 216000)], ["01:00:00:00"]),
        # Whole-number rates count the same way; frame 90000 at 25 fps is exactly one hour.
        (Fraction(25, 1), [(0, 90000)], ["01:00:00:00"]),
    ],
)
def test_write_scene_list_edl_counts_frames_at_nominal_rate(
    tmp_path: Path, fps: Fraction, frames, expected
):
    """Non-drop-frame timecodes count 24/30/60 frames per timecode second at NTSC rates rather
    than following wall-clock seconds, which drifts about 3.6 s/hour (#593)."""
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, _fake_scenes(fps, frames))
    events = [line for line in output_path.read_text().splitlines() if " AX V " in line]
    assert [line.split()[5] for line in events] == expected


def test_write_scene_list_edl_start_timecode_ntsc_round_trips(tmp_path: Path):
    """A start timecode is read as non-drop-frame too, so `01:00:00:00` at 29.97 fps is written
    back as `01:00:00:00` (previously `00:59:59:29`) (#593)."""
    scenes = _fake_scenes(Fraction(30000, 1001), [(0, 30)])
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, scenes, start_timecode="01:00:00:00")
    assert "001  AX V     C        01:00:00:00 01:00:01:00 01:00:00:00 01:00:01:00" in (
        output_path.read_text()
    )


def test_write_scene_list_edl_start_timecode_ff_bound_uses_nominal_rate():
    """At 29.97 fps the FF field runs 00-29, matching the 30 frames per NDF timecode second."""
    scenes = _fake_scenes(Fraction(30000, 1001), [(0, 30)])
    write_scene_list_edl(StringIO(), scenes, start_timecode="00:00:00:29")
    with pytest.raises(ValueError, match="FF<30"):
        write_scene_list_edl(StringIO(), scenes, start_timecode="00:00:00:30")


def test_write_scene_list_edl_non_standard_rate_uses_wall_clock(tmp_path: Path):
    """Rates with no nominal frame count (here 12.5 fps) follow wall-clock seconds, with the frame
    field counted from the first frame of each second (#647)."""
    scenes = _fake_scenes(Fraction(25, 2), [(0, 12), (12, 13), (13, 25)])
    output_path = tmp_path / "scenes.edl"
    write_scene_list_edl(output_path, scenes, start_timecode="00:00:01:00")
    content = output_path.read_text()
    # One second at 12.5 fps starts at frame round(12.5) = 12, so the start timecode shifts every
    # event by 12 frames. Second 2 starts at frame 25 and second 3 at frame round(37.5) = 38.
    assert "001  AX V     C        00:00:01:00 00:00:01:12 00:00:01:00 00:00:01:12" in content
    assert "002  AX V     C        00:00:01:12 00:00:02:00 00:00:01:12 00:00:02:00" in content
    assert "003  AX V     C        00:00:02:00 00:00:02:12 00:00:02:00 00:00:02:12" in content


@pytest.mark.parametrize(
    "fps",
    [
        # No nominal rate (#647).
        Fraction(25, 2),
        Fraction(59, 2),
        Fraction(273, 10),
        Fraction(24000, 1007),
        12.5,
        # Nominal rates (#593).
        Fraction(24000, 1001),
        Fraction(30000, 1001),
        Fraction(24, 1),
    ],
)
def test_edl_timecode_round_trips(fps: Fraction | float):
    """Every EDL timecode parses back to the frame it was written for (#647)."""
    for frame_num in range(5000):
        timecode = _edl_timecode(FrameTimecode(frame_num, fps))
        assert _parse_edl_start_timecode(timecode, fps) == frame_num, timecode


@pytest.mark.parametrize(
    "fps,frame_num", [(Fraction(25, 2), 45000), (Fraction(24000, 1007), 85799)]
)
def test_edl_timecode_non_standard_rate_does_not_drift(fps: Fraction, frame_num: int):
    """One hour of frames is one hour of timecode at rates with no nominal rate (#647)."""
    assert _edl_timecode(FrameTimecode(frame_num, fps)) == "01:00:00:00"


def test_write_scene_list_ffmetadata(tmp_path: Path):
    """FFmetadata output has the header and one chapter block per scene, in milliseconds."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 90)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(output_path, scenes)

    assert output_path.read_text() == (
        ";FFMETADATA1\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=Scene 1\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=3000\ntitle=Scene 2\n"
    )


def test_write_scene_list_ffmetadata_empty_scene_list(tmp_path: Path):
    """An empty scene list still writes a valid FFmetadata header with no chapters."""
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(output_path, [])
    assert output_path.read_text() == ";FFMETADATA1\n"


def test_write_scene_list_html_empty_scene_list(tmp_path: Path):
    """An empty scene list still writes the HTML page, with a header row and no scene rows."""
    output_path = tmp_path / "scenes.html"
    write_scene_list_html(str(output_path), [])
    text = output_path.read_text(encoding="utf-8")
    assert "Timecode List:" in text
    assert "<th>Scene Number</th>" in text
    assert "<td>" not in text.split("Scene Number")[1]


def test_write_scene_list_html_scene_rows(tmp_path: Path):
    """Each scene is written as one row after the header row."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    output_path = tmp_path / "scenes.html"
    write_scene_list_html(str(output_path), scenes)
    text = output_path.read_text(encoding="utf-8")
    scene_table = text.split("Scene Number")[1]
    assert scene_table.count("<tr>") == len(scenes)
    assert "<td>00:00:01.000</td>" in scene_table


@pytest.mark.parametrize("target_kind", _OUTPUT_TARGET_KINDS)
def test_write_scene_list_ffmetadata_output_target(tmp_path: Path, target_kind: str):
    """FFmetadata output accepts a file handle, string, Path, or bytes path."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_target, read_output = _make_output_target(tmp_path, target_kind, "chapters.txt")
    write_scene_list_ffmetadata(output_target, scenes, title_format_template="Tést $SCENE_NUMBER")
    text = read_output()
    assert text.startswith(";FFMETADATA1\n")
    assert "title=Tést 1" in text
    assert "\r\n" not in text


@pytest.mark.parametrize(
    "fps,end_frame,expected_end_ms",
    [
        (Fraction(24, 1), 7200, 300000),
        (Fraction(25, 1), 7200, 288000),
        (Fraction(30, 1), 7200, 240000),
        (Fraction(24000, 1001), 7200, 300300),
        (Fraction(30000, 1001), 7200, 240240),
        (Fraction(60000, 1001), 7200, 120120),
    ],
)
def test_write_scene_list_ffmetadata_frame_rates(
    tmp_path: Path, fps: Fraction, end_frame: int, expected_end_ms: int
):
    """Chapter times match the exact frame time at both whole and fractional frame rates."""
    scenes = _fake_scenes(fps, [(0, end_frame)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(output_path, scenes)
    assert f"END={expected_end_ms}\n" in output_path.read_text()


def test_write_scene_list_ffmetadata_rounds_up(tmp_path: Path):
    """Chapter times round up to the next millisecond, so a chapter never starts before its scene.
    Frame 12 at 23.976 fps is at 500.5 ms, which should be written as 501."""
    scenes = _fake_scenes(Fraction(24000, 1001), [(0, 12), (12, 24)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(output_path, scenes)
    content = output_path.read_text()
    assert "START=0\nEND=501\n" in content
    assert "START=501\nEND=1001\n" in content


def test_write_scene_list_ffmetadata_title_format(tmp_path: Path):
    """title_format_template replaces $SCENE_NUMBER with the 1-based scene number."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60), (60, 90)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(output_path, scenes, title_format_template="Shot $SCENE_NUMBER")
    titles = [line for line in output_path.read_text().splitlines() if line.startswith("title=")]
    assert titles == ["title=Shot 1", "title=Shot 2", "title=Shot 3"]


def test_write_scene_list_ffmetadata_video_name(tmp_path: Path):
    """$VIDEO_NAME is replaced with video_name, and left as-is when no video_name is given."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(
        output_path, scenes, title_format_template="$VIDEO_NAME $SCENE_NUMBER", video_name="clip"
    )
    assert "title=clip 1\n" in output_path.read_text()
    write_scene_list_ffmetadata(
        output_path, scenes, title_format_template="$VIDEO_NAME $SCENE_NUMBER"
    )
    assert "title=$VIDEO_NAME 1\n" in output_path.read_text()


@pytest.mark.parametrize(
    "template,video_name,expected_title",
    [
        # A video name containing a placeholder is inserted literally.
        ("$VIDEO_NAME - $SCENE_NUMBER", "clip $SCENE_NUMBER", "clip $SCENE_NUMBER - 1"),
        # An escaped "$$" in the template produces a literal "$" and is not substituted again.
        ("$$SCENE_NUMBER $VIDEO_NAME", "clip", "$SCENE_NUMBER clip"),
        ("$$VIDEO_NAME $SCENE_NUMBER", "clip", "$VIDEO_NAME 1"),
    ],
)
def test_write_scene_list_ffmetadata_single_pass_substitution(
    tmp_path: Path, template: str, video_name: str, expected_title: str
):
    """Placeholders are substituted in one pass, so substituted values are never re-expanded."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(
        output_path, scenes, title_format_template=template, video_name=video_name
    )
    assert f"title={expected_title}\n" in output_path.read_text()


def test_write_scene_list_ffmetadata_escapes_title(tmp_path: Path):
    """Special characters in chapter titles are escaped so ffmpeg reads them literally."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "chapters.txt"
    write_scene_list_ffmetadata(output_path, scenes, title_format_template="A=B; #$SCENE_NUMBER")
    assert "title=A\\=B\\; \\#1\n" in output_path.read_text()


@pytest.mark.parametrize(
    "value,expected",
    [
        ("Scene 1", "Scene 1"),
        ("a=b", "a\\=b"),
        ("a;b", "a\\;b"),
        ("#1", "\\#1"),
        ("back\\slash", "back\\\\slash"),
        ("two\nlines", "two\\\nlines"),
        ("two\r\nlines", "two\\\r\\\nlines"),
        ("ends in \\", "ends in \\\\ "),
        ("=;#\\", "\\=\\;\\#\\\\ "),
    ],
)
def test_escape_ffmetadata(value: str, expected: str):
    """Each FFmetadata special character is escaped with a single backslash."""
    assert _escape_ffmetadata(value) == expected


@pytest.mark.skipif(not is_ffmpeg_available(), reason="ffmpeg is not available")
def test_write_scene_list_ffmetadata_ffmpeg_roundtrip(test_video_file, tmp_path: Path):
    """ffmpeg can mux the generated chapters into a video and reads them back."""
    import subprocess

    scenes = _fake_scenes(_FPS_CFR, [(0, 30), (30, 60)])
    chapters_path = tmp_path / "chapters.txt"
    output_path = tmp_path / "output.mp4"
    write_scene_list_ffmetadata(chapters_path, scenes)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            test_video_file,
            "-i",
            str(chapters_path),
            "-map_chapters",
            "1",
            "-codec",
            "copy",
            str(output_path),
        ],
        check=True,
    )
    probe = subprocess.run(
        ["ffmpeg", "-i", str(output_path)], capture_output=True, text=True, check=False
    )
    assert "Chapter #0:0: start 0.000000, end 1.000000" in probe.stderr
    assert "Chapter #0:1: start 1.000000, end 2.000000" in probe.stderr
    assert "title           : Scene 2" in probe.stderr


def test_write_scene_list_fcpx(tmp_path: Path):
    """FCPXML output declares version 1.9, rational time strings, and an asset-clip per scene."""
    scenes = _fake_scenes(_FPS_NTSC, [(48, 96), (96, 144)])
    output_path = tmp_path / "scenes.xml"
    # `video_path` need not exist; only `.absolute().as_uri()` is called on it.
    write_scene_list_fcpx(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "fake_video.mp4",
        frame_rate=_FPS_NTSC,
        frame_size=(1280, 544),
    )

    root = ElementTree.parse(output_path).getroot()
    assert root.tag == "fcpxml"
    assert root.attrib["version"] == "1.9"

    fmt = root.find("resources/format")
    assert fmt is not None
    # 24000/1001 fps -> frameDuration is the reciprocal: 1001/24000s.
    assert fmt.attrib["frameDuration"] == "1001/24000s"
    assert fmt.attrib["width"] == "1280"
    assert fmt.attrib["height"] == "544"

    media_rep = root.find("resources/asset/media-rep")
    assert media_rep is not None
    assert media_rep.attrib["src"].startswith("file://")

    clips = root.findall("library/event/project/sequence/spine/asset-clip")
    assert len(clips) == 2
    for clip in clips:
        for attr in ("offset", "start", "duration"):
            assert clip.attrib[attr].endswith("s")


def test_write_scene_list_fcpx_accepts_float_frame_rate(tmp_path: Path):
    """FCPXML accepts a float frame rate, snapping it to the same rational rate as FCP7."""
    scenes = _fake_scenes(_FPS_NTSC, [(48, 96), (96, 144)])
    exact_path = tmp_path / "exact.xml"
    float_path = tmp_path / "float.xml"
    for path, rate in ((exact_path, _FPS_NTSC), (float_path, float(_FPS_NTSC))):
        write_scene_list_fcpx(
            output_path=path,
            scene_list=scenes,
            video_path=tmp_path / "fake_video.mp4",
            frame_rate=rate,
            frame_size=(1280, 544),
        )

    assert float_path.read_text() == exact_path.read_text()
    fmt = ElementTree.parse(float_path).getroot().find("resources/format")
    assert fmt is not None
    assert fmt.attrib["frameDuration"] == "1001/24000s"


def test_write_scene_list_fcpx_source_duration_and_offsets(tmp_path: Path):
    """Asset duration uses source_duration, clip offsets start at 0s, and sequence matches spine."""
    fps = Fraction(30000, 1001)
    scenes = _fake_scenes(fps, [(60, 120), (120, 180)])
    source_duration = FrameTimecode(720, fps=fps)
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcpx(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "testvideo.mp4",
        frame_rate=fps,
        frame_size=(1280, 720),
        source_duration=source_duration,
    )

    root = ElementTree.parse(output_path).getroot()
    asset = root.find("resources/asset")
    assert asset is not None
    # 720 frames at 30000/1001 fps = 24.024s = 3003/125s.
    assert asset.attrib["duration"] == "3003/125s"

    sequence = root.find("library/event/project/sequence")
    assert sequence is not None
    # Spine spans 120 frames = 4.004s = 1001/250s.
    assert sequence.attrib["duration"] == "1001/250s"

    clips = root.findall("library/event/project/sequence/spine/asset-clip")
    assert [(c.attrib["offset"], c.attrib["start"], c.attrib["duration"]) for c in clips] == [
        ("0s", "1001/500s", "1001/500s"),
        ("1001/500s", "1001/250s", "1001/500s"),
    ]


@pytest.mark.parametrize("source_frames", [None, 0, 100])
def test_write_scene_list_fcpx_source_duration_fallback_and_non_contiguous(
    tmp_path: Path, source_frames: int | None
):
    """Without a usable source_duration, asset covers the last scene end; spine offsets pack clips."""
    scenes = _fake_scenes(_FPS_NTSC, [(48, 96), (144, 192)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcpx(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "fake_video.mp4",
        frame_rate=_FPS_NTSC,
        frame_size=(1280, 544),
        source_duration=(
            None if source_frames is None else FrameTimecode(source_frames, fps=_FPS_NTSC)
        ),
    )

    root = ElementTree.parse(output_path).getroot()
    asset = root.find("resources/asset")
    assert asset is not None
    # Last scene ends at frame 192 = 192 * 1001/24000s = 1001/125s.
    assert asset.attrib["duration"] == "1001/125s"

    sequence = root.find("library/event/project/sequence")
    assert sequence is not None
    # Spine contains two 48-frame clips = 96 * 1001/24000s = 1001/250s.
    assert sequence.attrib["duration"] == "1001/250s"

    clips = root.findall("library/event/project/sequence/spine/asset-clip")
    assert [(c.attrib["offset"], c.attrib["start"], c.attrib["duration"]) for c in clips] == [
        ("0s", "1001/500s", "1001/500s"),
        ("1001/500s", "3003/500s", "1001/500s"),
    ]


def test_write_scene_list_fcpx_video_name_defaults_to_path_stem(tmp_path: Path):
    """Omitting `video_name` falls back to the stem of `video_path`."""
    scenes = _fake_scenes(_FPS_NTSC, [(0, 24)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcpx(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "my_clip.mp4",
        frame_rate=_FPS_NTSC,
        frame_size=(640, 360),
    )
    root = ElementTree.parse(output_path).getroot()
    asset = root.find("resources/asset")
    assert asset is not None and asset.attrib["name"] == "my_clip"


@pytest.mark.parametrize("target_kind", _OUTPUT_TARGET_KINDS)
def test_write_scene_list_fcpx_output_target(tmp_path: Path, target_kind: str):
    """FCPXML output accepts a file handle, string, Path, or bytes path."""
    scenes = _fake_scenes(_FPS_NTSC, [(48, 96), (96, 144)])
    output_target, read_output = _make_output_target(tmp_path, target_kind, "scenes.xml")
    # `video_path` need not exist; only `.absolute().as_uri()` is called on it.
    write_scene_list_fcpx(
        output_path=output_target,
        scene_list=scenes,
        video_path=Path("fake_video.mp4"),
        frame_rate=_FPS_NTSC,
        frame_size=(1280, 544),
    )
    text = read_output()
    assert text.startswith('<?xml version="1.0"')
    assert "\r\n" not in text


def test_write_scene_list_fcp7(tmp_path: Path):
    """FCP7 xmeml declares version 5, a clipitem per scene, and a shared <file id> reference."""
    scenes = _fake_scenes(_FPS_NTSC, [(0, 48), (48, 96)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcp7(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "source.mp4",
        frame_rate=_FPS_NTSC,
        frame_size=(1920, 1080),
        source_duration=FrameTimecode(240, fps=_FPS_NTSC),
    )

    root = ElementTree.parse(output_path).getroot()
    assert root.tag == "xmeml"
    assert root.attrib["version"] == "5"

    ntsc = root.find("project/children/sequence/rate/ntsc")
    assert ntsc is not None and ntsc.text == "True"

    clipitems = root.findall("project/children/sequence/media/video/track/clipitem")
    assert len(clipitems) == 2
    # First clipitem carries the full <file> declaration; later ones reference it by id.
    first_file = clipitems[0].find("file")
    assert first_file is not None and first_file.attrib["id"] == "file1"
    pathurl = first_file.find("pathurl")
    assert pathurl is not None and pathurl.text is not None
    assert pathurl.text.startswith("file://")
    assert first_file.find("duration") is not None
    second_file = clipitems[1].find("file")
    assert second_file is not None and second_file.attrib["id"] == "file1"
    assert second_file.find("pathurl") is None


def test_write_scene_list_fcp7_cfr_sets_ntsc_false(tmp_path: Path):
    """Integer frame rates (denominator == 1) must set ntsc="False"."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcp7(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "source.mp4",
        frame_rate=_FPS_CFR,
        frame_size=(640, 360),
    )
    root = ElementTree.parse(output_path).getroot()
    ntsc = root.find("project/children/sequence/rate/ntsc")
    assert ntsc is not None and ntsc.text == "False"


def test_write_scene_list_fcp7_wraps_sequence_in_children(tmp_path: Path):
    """The `<sequence>` must be wrapped in `<children>` for Premiere Pro to import the file.

    A `<sequence>` placed directly under `<project>` makes Premiere fail the import with an
    empty error and create no sequence (#656).
    """
    scenes = _fake_scenes(_FPS_NTSC, [(0, 48), (48, 96)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcp7(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "source.mp4",
        frame_rate=_FPS_NTSC,
        frame_size=(1920, 1080),
    )
    root = ElementTree.parse(output_path).getroot()
    project = root.find("project")
    assert project is not None
    # No child of <project> other than <name> and <children>.
    assert [child.tag for child in project] == ["name", "children"]
    # <children> contains exactly the <sequence>.
    children = project.find("children")
    assert children is not None
    assert [child.tag for child in children] == ["sequence"]
    assert project.find("sequence") is None


def test_write_scene_list_fcp7_starts_timeline_at_zero_when_detection_is_offset(tmp_path: Path):
    """A scene list that starts after frame 0 must still place the first clip at 0 (#656).

    `time -s 10s -e 30s` hands the exporter scenes starting at 10s; each clipitem's `start`/`in`
    must be relative to the first scene so the sequence has no leading gap.
    """
    fps = Fraction(24000, 1001)
    # Scenes spanning 10s-30s are detected frames 240..720, as produced by `time -s 10s -e 30s`.
    scenes = _fake_scenes(fps, [(240, 480), (480, 720)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcp7(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "source.mp4",
        frame_rate=fps,
        frame_size=(1920, 1080),
    )
    root = ElementTree.parse(output_path).getroot()
    clipitems = root.findall("project/children/sequence/media/video/track/clipitem")
    assert len(clipitems) == 2

    def ints(clip: ElementTree.Element) -> dict[str, int]:
        return {
            tag: int(clip.findtext(tag, "0")) for tag in ("start", "end", "in", "out", "duration")
        }

    first, second = (ints(clip) for clip in clipitems)
    # The first clip begins at the timeline origin (no 10s gap), not at frame 240.
    assert first["start"] == 0
    assert first["end"] == 240
    # The second clip immediately follows the first.
    assert second["start"] == first["end"]
    assert second["end"] == 480
    # Source in/out points still address the 10s-30s span of the source media.
    assert first["in"] == 240
    assert first["out"] == 480
    assert second["in"] == 480
    assert second["out"] == 720
    # Total sequence duration covers only the detected span (20s), not the 30s offset.
    sequence_duration = int(root.findtext("project/children/sequence/duration", "0"))
    assert sequence_duration == second["end"]


def test_write_scene_list_fcp7_non_standard_rate_uses_consistent_frame_rate(tmp_path: Path):
    """Frame numbers must use the rate declared in `<rate>`, or cuts drift past the media (#656).

    At a non-standard rate such as `goldeneye-vfr.mp4`'s ~16.438 fps average, xmeml can only
    declare a rounded `16` fps rate. Frame numbers computed from the real 16.438 fps are
    interpreted by the NLE at the declared rate, placing the last clip past the source's end.
    """
    fps = Fraction(16438, 1000)
    source_frames = 1968  # ~119.7s at 16.438 fps
    scenes = _fake_scenes(fps, [(0, 1000), (1000, source_frames)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcp7(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "source.mp4",
        frame_rate=fps,
        frame_size=(1920, 1080),
        source_duration=FrameTimecode(source_frames, fps=fps),
    )
    root = ElementTree.parse(output_path).getroot()

    timebase = int(root.findtext("project/children/sequence/rate/timebase", "0"))
    ntsc = root.findtext("project/children/sequence/rate/ntsc")
    assert timebase == 16
    # A VFR average is not NTSC; only N * 1000/1001 rates set ntsc=True.
    assert ntsc == "False"
    declared_fps = Fraction(timebase, 1)

    clipitems = root.findall("project/children/sequence/media/video/track/clipitem")
    assert len(clipitems) == 2
    last_clip = clipitems[-1]
    last_start = int(last_clip.findtext("start", "0"))
    last_end = int(last_clip.findtext("end", "0"))
    # At the declared 16 fps, the last clip starts and ends at the scene's true wall-clock
    # position (~60.8s and ~119.7s), not at 1968 / 16 fps = 123.0s past the end of the source.
    for frame, expected_seconds in (
        (last_start, scenes[-1][0].seconds),
        (last_end, scenes[-1][1].seconds),
    ):
        assert abs(Fraction(frame, 1) / declared_fps - Fraction(expected_seconds)) <= Fraction(
            1, declared_fps
        )
    # The source file duration is expressed in the same declared rate, so it does not end
    # before the last clip does.
    file_duration = int(clipitems[0].findtext("file/duration", "0"))
    assert file_duration >= last_end


@pytest.mark.parametrize("source_frames", [None, 0, 600])
@pytest.mark.parametrize("fps", [Fraction(34651, 2108), Fraction(25, 2), Fraction(299, 10)])
def test_write_scene_list_fcp7_non_standard_rate_with_offset_start(
    tmp_path: Path, fps: Fraction, source_frames: int | None
):
    """Clips have the same length on the timeline and in the source at a non-standard rate (#656).

    The file duration must also include the last clip if `source_duration` is not usable.
    """
    scenes = _fake_scenes(fps, [(frame, frame + 37) for frame in range(101, 471, 37)])
    output_path = tmp_path / "scenes.xml"
    write_scene_list_fcp7(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "source.mp4",
        frame_rate=fps,
        frame_size=(1920, 1080),
        source_duration=None if source_frames is None else FrameTimecode(source_frames, fps=fps),
    )
    sequence = ElementTree.parse(output_path).getroot().find("project/children/sequence")
    assert sequence is not None

    timeline_end = 0
    source_end = 0
    for clip in sequence.findall("media/video/track/clipitem"):
        start, end, clip_in, clip_out = (
            int(clip.findtext(tag, "-1")) for tag in ("start", "end", "in", "out")
        )
        assert start == timeline_end
        assert end - start == clip_out - clip_in
        timeline_end = end
        source_end = clip_out
    assert int(sequence.findtext("duration", "0")) == timeline_end
    assert int(sequence.findtext("media/video/track/clipitem/file/duration", "0")) >= source_end


@pytest.mark.parametrize("target_kind", _OUTPUT_TARGET_KINDS)
def test_write_scene_list_fcp7_output_target(tmp_path: Path, target_kind: str):
    """FCP7 XML output accepts a file handle, string, Path, or bytes path."""
    scenes = _fake_scenes(_FPS_CFR, [(0, 30)])
    output_target, read_output = _make_output_target(tmp_path, target_kind, "scenes.xml")
    write_scene_list_fcp7(
        output_target,
        scene_list=scenes,
        video_path=Path("source.mp4"),
        frame_rate=_FPS_CFR,
        frame_size=(640, 360),
    )
    text = read_output()
    assert text.startswith('<?xml version="1.0"')
    assert "\r\n" not in text


def test_write_scene_list_otio(tmp_path: Path):
    """OTIO output is valid JSON with a Timeline.1 schema and one Clip.2 per scene per track."""
    scenes = _fake_scenes(_FPS_NTSC, [(24, 72), (72, 120)])
    output_path = tmp_path / "scenes.otio"
    write_scene_list_otio(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "clip.mp4",
        frame_rate=_FPS_NTSC,
        name="my-timeline",
    )

    doc = json.loads(output_path.read_text())
    assert doc["OTIO_SCHEMA"] == "Timeline.1"
    assert doc["name"] == "my-timeline"
    assert doc["global_start_time"]["rate"] == pytest.approx(float(_FPS_NTSC))

    tracks = doc["tracks"]["children"]
    # Default `audio=True` yields both a video and an audio track.
    assert [t["kind"] for t in tracks] == ["Video", "Audio"]
    for track in tracks:
        assert len(track["children"]) == len(scenes)
        for clip in track["children"]:
            assert clip["OTIO_SCHEMA"] == "Clip.2"
            ref = clip["media_references"]["DEFAULT_MEDIA"]
            assert ref["OTIO_SCHEMA"] == "ExternalReference.1"
            assert Path(ref["target_url"]).is_absolute()


def test_write_scene_list_otio_no_audio(tmp_path: Path):
    """`audio=False` omits the audio track."""
    scenes = _fake_scenes(_FPS_NTSC, [(0, 24)])
    output_path = tmp_path / "scenes.otio"
    write_scene_list_otio(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "clip.mp4",
        frame_rate=_FPS_NTSC,
        audio=False,
    )
    doc = json.loads(output_path.read_text())
    tracks = doc["tracks"]["children"]
    assert [t["kind"] for t in tracks] == ["Video"]


def test_write_scene_list_otio_rational_time_precision(tmp_path: Path):
    """Serialized frame-count values must be free of sub-10us float drift (cf. 914ca31)."""
    # Frames on integer-frame boundaries under NTSC 24000/1001: seconds * 23.976...
    # should land on integers but floats can produce values like 214.00001 without
    # the explicit round(..., 6) in the writer.
    scenes = _fake_scenes(
        _FPS_NTSC,
        [(start, start + 24) for start in (0, 24, 48, 96, 120)],
    )
    output_path = tmp_path / "scenes.otio"
    write_scene_list_otio(
        output_path=output_path,
        scene_list=scenes,
        video_path=tmp_path / "clip.mp4",
        frame_rate=_FPS_NTSC,
    )
    doc = json.loads(output_path.read_text())
    for track in doc["tracks"]["children"]:
        for clip in track["children"]:
            for key in ("start_time", "duration"):
                value = clip["source_range"][key]["value"]
                assert value == round(value, 6), f"value {value!r} carries sub-10us float drift"


@pytest.mark.parametrize("target_kind", _OUTPUT_TARGET_KINDS)
def test_write_scene_list_otio_output_target(tmp_path: Path, target_kind: str):
    """OTIO output accepts a file handle, string, Path, or bytes path."""
    scenes = _fake_scenes(_FPS_NTSC, [(24, 72), (72, 120)])
    output_target, read_output = _make_output_target(tmp_path, target_kind, "scenes.otio")
    write_scene_list_otio(
        output_path=output_target,
        scene_list=scenes,
        video_path=tmp_path / "clip.mp4",
        frame_rate=_FPS_NTSC,
        name="my-timeline",
    )
    text = read_output()
    assert "\r\n" not in text
    doc = json.loads(text)
    assert doc["OTIO_SCHEMA"] == "Timeline.1"


@pytest.mark.parametrize("frame_rate", [_FPS_CFR, _FPS_NTSC])
@pytest.mark.parametrize("audio", [False, True])
@pytest.mark.parametrize("ranges", [[], [(0, 24)], [(2400, 4800)], [(24, 72), (3000, 3600)]])
def test_write_scene_list_otio_unknown_available_range(tmp_path, frame_rate, audio, ranges):
    """Scene ranges do not reveal the source video's full available duration."""
    output_path = tmp_path / "scenes.otio"
    write_scene_list_otio(
        output_path,
        scene_list=_fake_scenes(frame_rate, ranges),
        video_path=tmp_path / "source.mp4",
        frame_rate=frame_rate,
        audio=audio,
    )

    doc = json.loads(output_path.read_text())
    tracks = doc["tracks"]["children"]
    assert len(tracks) == (2 if audio else 1)
    for track in tracks:
        assert len(track["children"]) == len(ranges)
        for clip, (start, end) in zip(track["children"], ranges, strict=True):
            ref = clip["media_references"]["DEFAULT_MEDIA"]
            assert ref["available_range"] is None
            assert clip["source_range"]["start_time"]["value"] == pytest.approx(start)
            assert clip["source_range"]["duration"]["value"] == pytest.approx(end - start)


@pytest.mark.parametrize("frame_rate", [_FPS_CFR, _FPS_NTSC])
@pytest.mark.parametrize("source_frame_rate", [_FPS_CFR, _FPS_NTSC])
@pytest.mark.parametrize("source_frames", [0, 6000])
@pytest.mark.parametrize("audio", [False, True])
def test_write_scene_list_otio_source_duration(
    tmp_path, frame_rate, source_frame_rate, source_frames, audio
):
    """Available media duration uses the full source, not the selected scenes."""
    source_duration = FrameTimecode(source_frames, fps=source_frame_rate)
    ranges = [(24, 72), (120, 180)] if source_frames else [(0, 0)]
    output_path = tmp_path / "scenes.otio"
    write_scene_list_otio(
        output_path,
        scene_list=_fake_scenes(frame_rate, ranges),
        video_path=tmp_path / "source.mp4",
        frame_rate=frame_rate,
        audio=audio,
        source_duration=source_duration,
    )

    doc = json.loads(output_path.read_text())
    fps = float(frame_rate)
    expected_duration = round(source_duration.seconds * fps, 6)
    tracks = doc["tracks"]["children"]
    assert len(tracks) == (2 if audio else 1)
    for track in tracks:
        assert len(track["children"]) == len(ranges)
        for clip, (start, end) in zip(track["children"], ranges, strict=True):
            available = clip["media_references"]["DEFAULT_MEDIA"]["available_range"]
            assert available["OTIO_SCHEMA"] == "TimeRange.1"
            assert available["start_time"] == {
                "OTIO_SCHEMA": "RationalTime.1",
                "rate": fps,
                "value": 0.0,
            }
            assert available["duration"] == {
                "OTIO_SCHEMA": "RationalTime.1",
                "rate": fps,
                "value": expected_duration,
            }
            assert clip["source_range"]["start_time"]["value"] == pytest.approx(start)
            assert clip["source_range"]["duration"]["value"] == pytest.approx(end - start)


@pytest.mark.parametrize("total_scenes, first", [(999, "001"), (1000, "0001"), (1001, "0001")])
def test_default_formatter_scene_number_width(total_scenes: int, first: str):
    """All scene numbers have as many digits as the last one, so the file names sort."""
    scene = SceneMetadata(
        index=0, start=FrameTimecode(0, fps=10.0), end=FrameTimecode(10, fps=10.0)
    )
    video = VideoMetadata(name="video", path=Path("video.mp4"), total_scenes=total_scenes)
    assert default_formatter("$SCENE_NUMBER")(video, scene) == first
