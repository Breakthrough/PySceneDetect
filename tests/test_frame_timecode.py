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
"""PySceneDetect scenedetect.timecode Tests

This file includes unit tests for the scenedetect.timecode module (specifically, the
FrameTimecode object, used for representing frame-accurate timestamps and time values).

These unit tests test the FrameTimecode object with respect to object construction,
testing argument format/limits, operators (addition/subtraction), and conversion
to and from various time formats like integer frame number, float number of seconds,
or string HH:MM:SS[.nnn]. timecode format.
"""

# Third-Party Library Imports
import importlib
import math
import numbers
import random
import subprocess
import sys
import typing as ty
import warnings
from fractions import Fraction
from pathlib import Path

import pytest

from scenedetect import (
    ContentDetector,
    SceneManager,
    StatsManager,
    detect,
    open_video,
    save_images,
    write_scene_list,
    write_scene_list_html,
)

# Standard Library Imports
from scenedetect.backends import VideoStreamConcat
from scenedetect.common import (
    MAX_FPS_DELTA,
    FrameDuration,
    FramePosition,
    FrameTimecode,
    Timecode,
    TimecodeLike,
    framerate_to_fraction,
    parse_frame_or_time,
)
from scenedetect.detector import FlashFilter
from scenedetect.output import (
    write_scene_list_edl,
    write_scene_list_fcp7,
    write_scene_list_otio,
)
from scenedetect.output.image import _get_num_images


def test_framerate():
    """Test FrameTimecode constructor argument "fps"."""
    # Not passing fps results in TypeError.
    with pytest.raises(TypeError):
        FrameTimecode()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        FrameTimecode(timecode=0, fps=None)
    with pytest.raises(TypeError):
        FrameTimecode(
            timecode=None,  # type: ignore[arg-type]
            fps=FrameTimecode(timecode=0, fps=None),
        )
    # Test zero FPS/negative.
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=0.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=-1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=-100.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=0.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=-1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=-1000.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=0, fps=MAX_FPS_DELTA / 2)
    # Test positive framerates.
    assert FrameTimecode(timecode=0, fps=1.0).frame_num == 0
    assert FrameTimecode(timecode=0, fps=10.0).frame_num == 0
    assert FrameTimecode(timecode=0, fps=MAX_FPS_DELTA * 2).frame_num == 0
    assert FrameTimecode(timecode=0, fps=1000.0).frame_num == 0
    assert FrameTimecode(timecode=0, fps=1000.0).frame_num == 0
    # Reject framerates too small for equality testing or potential divide by zero situations.
    with pytest.raises(ValueError):
        assert FrameTimecode(timecode=0, fps=MAX_FPS_DELTA).frame_num == 0


def test_frame_rate_property():
    """`frame_rate` returns an exact Fraction; `framerate` returns the float equivalent."""
    # Integer rate.
    tc = FrameTimecode(timecode=0, fps=30.0)
    assert tc.frame_rate == Fraction(30, 1)
    assert isinstance(tc.frame_rate, Fraction)
    with pytest.warns(DeprecationWarning, match="frame_rate"):
        legacy_frame_rate = tc.framerate

    assert legacy_frame_rate == 30.0
    assert isinstance(legacy_frame_rate, float)
    # Constructed directly from a Fraction (the exact form for NTSC rates).
    tc = FrameTimecode(timecode=0, fps=Fraction(30000, 1001))
    assert tc.frame_rate == Fraction(30000, 1001)
    with pytest.warns(DeprecationWarning, match="frame_rate"):
        assert tc.framerate == pytest.approx(float(Fraction(30000, 1001)))
    tc = FrameTimecode(timecode=0, fps=Fraction(24000, 1001))
    assert tc.frame_rate == Fraction(24000, 1001)
    # time_base equals 1 / frame_rate for CFR sources.
    assert tc.frame_rate is not None
    assert tc.time_base == 1 / tc.frame_rate


def test_frame_rate_for_vfr():
    """For Timecode-backed instances, frame_rate is the approximation passed via fps."""
    fps = Fraction(24000, 1001)
    tc = FrameTimecode(timecode=Timecode(pts=1001, time_base=Fraction(1, 24000)), fps=fps)
    # frame_rate exposes the rate carried by the FrameTimecode (an approximation for VFR).
    assert tc.frame_rate == fps
    # time_base is authoritative for VFR and need not equal 1 / frame_rate.
    assert tc.time_base == Fraction(1, 24000)
    assert tc.frame_rate is not None
    assert tc.time_base != 1 / tc.frame_rate


def test_frame_num_and_frame_rate_are_read_only():
    """Per migration guide, `frame_num`, `frame_rate`, and the legacy `framerate` alias are
    read-only properties; callers must construct a new FrameTimecode to change them."""
    tc = FrameTimecode(timecode=0, fps=30.0)
    for attr in ("frame_num", "frame_rate", "framerate"):
        with pytest.raises(AttributeError):
            setattr(tc, attr, 99)


def test_equal_frame_rate_legacy_alias():
    """`equal_framerate()` is the deprecated alias for `equal_frame_rate()` (issue #548).
    Both forms should produce identical results for every accepted operand type."""
    tc = FrameTimecode(timecode=0, fps=30.0)
    # float, Fraction, FrameTimecode operands.
    other_tc = FrameTimecode(timecode=0, fps=30.0)
    for other in (30.0, Fraction(30, 1), other_tc):
        expected = tc.equal_frame_rate(other)
        with pytest.warns(DeprecationWarning, match="equal_frame_rate"):
            actual = tc.equal_framerate(other)
        assert actual == expected
        assert actual is True
    # Mismatched rate.
    assert tc.equal_frame_rate(24.0) is False
    with pytest.warns(DeprecationWarning, match="equal_frame_rate"):
        assert tc.equal_framerate(24.0) is False


def test_timecode_numeric():
    """Test FrameTimecode constructor argument "timecode" with numeric arguments."""
    with pytest.raises(ValueError):
        FrameTimecode(timecode=-1, fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=-1.0, fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=-0.1, fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode=-1.0 / 1000, fps=1.0)
    assert FrameTimecode(timecode=0, fps=1.0).frame_num == 0
    assert FrameTimecode(timecode=1, fps=1.0).frame_num == 1
    assert FrameTimecode(timecode=0.0, fps=1.0).frame_num == 0
    assert FrameTimecode(timecode=1.0, fps=1.0).frame_num == 1


def test_timecode_string():
    """Test FrameTimecode constructor argument "timecode" with string arguments."""
    # Invalid strings:
    with pytest.raises(ValueError):
        FrameTimecode(timecode="-1", fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="-1.0", fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="-0.1", fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="1.9x", fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="1x", fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="1.9.9", fps=1.0)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="1.0-", fps=1.0)

    # Frame number integer [int->str] ('%d', integer number as string)
    assert FrameTimecode(timecode="0", fps=1.0).frame_num == 0
    assert FrameTimecode(timecode="1", fps=1.0).frame_num == 1
    assert FrameTimecode(timecode="10", fps=1.0).frame_num == 10

    # Seconds format [float->str] ('%f', number as string)
    assert FrameTimecode(timecode="0.0", fps=1.0).frame_num == 0
    assert FrameTimecode(timecode="1.0", fps=1.0).frame_num == 1
    assert FrameTimecode(timecode="10.0", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="10.0000000000", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="10.100", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="1.100", fps=10.0).frame_num == 11

    # Seconds format [float->str] ('%fs', number as string followed by 's' for seconds)
    assert FrameTimecode(timecode="0s", fps=1.0).frame_num == 0
    assert FrameTimecode(timecode="1s", fps=1.0).frame_num == 1
    assert FrameTimecode(timecode="10s", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="10.0s", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="10.0000000000s", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="10.100s", fps=1.0).frame_num == 10
    assert FrameTimecode(timecode="1.100s", fps=10.0).frame_num == 11

    # Standard timecode format [timecode->str] ('HH:MM:SS[.nnn]', where [.nnn] is optional)
    assert FrameTimecode(timecode="00:00:01", fps=1.0).frame_num == 1
    assert FrameTimecode(timecode="00:00:01.9999", fps=1.0).frame_num == 2
    assert FrameTimecode(timecode="00:00:02.0000", fps=1.0).frame_num == 2
    assert FrameTimecode(timecode="00:00:02.0001", fps=1.0).frame_num == 2

    # MM:SS[.nnn] is also allowed
    assert FrameTimecode(timecode="00:01", fps=1.0).frame_num == 1
    assert FrameTimecode(timecode="00:01.9999", fps=1.0).frame_num == 2
    assert FrameTimecode(timecode="00:02.0000", fps=1.0).frame_num == 2
    assert FrameTimecode(timecode="00:02.0001", fps=1.0).frame_num == 2

    # Conversion edge cases
    assert FrameTimecode(timecode="00:00:01", fps=10.0).frame_num == 10
    assert FrameTimecode(timecode="00:00:00.5", fps=10.0).frame_num == 5
    assert FrameTimecode(timecode="00:00:00.100", fps=10.0).frame_num == 1
    assert FrameTimecode(timecode="00:00:00.001", fps=1000.0).frame_num == 1

    assert FrameTimecode(timecode="00:00:59.999", fps=1.0).frame_num == 60
    assert FrameTimecode(timecode="00:01:00.000", fps=1.0).frame_num == 60
    assert FrameTimecode(timecode="00:01:00.001", fps=1.0).frame_num == 60

    assert FrameTimecode(timecode="00:59:59.999", fps=1.0).frame_num == 3600
    assert FrameTimecode(timecode="01:00:00.000", fps=1.0).frame_num == 3600
    assert FrameTimecode(timecode="01:00:00.001", fps=1.0).frame_num == 3600

    # Check too many ":" characters (https://github.com/Breakthrough/PySceneDetect/issues/476)
    with pytest.raises(ValueError):
        FrameTimecode(timecode="01:01:00:00.001", fps=1.0)


def test_get_frames():
    """Test FrameTimecode get_frames() method."""
    assert FrameTimecode(timecode=1, fps=1.0).frame_num == 1
    assert FrameTimecode(timecode=1000, fps=60.0).frame_num == 1000
    assert FrameTimecode(timecode=1000000000, fps=29.97).frame_num == 1000000000

    assert FrameTimecode(timecode=1.0, fps=1.0).frame_num == int(1.0 / 1.0)
    assert FrameTimecode(timecode=1000.0, fps=60.0).frame_num == int(1000.0 * 60.0)
    # 29.97 snaps to exact NTSC Fraction(30000, 1001), so expected is computed from that
    # rational rather than the lossy float multiplication.
    assert FrameTimecode(timecode=1000000000.0, fps=29.97).frame_num == round(
        1000000000.0 * 30000 / 1001
    )

    assert FrameTimecode(timecode="00:00:02.0000", fps=1.0).frame_num == 2
    assert FrameTimecode(timecode="00:00:00.5", fps=10.0).frame_num == 5
    assert FrameTimecode(timecode="00:00:01", fps=10.0).frame_num == 10
    assert FrameTimecode(timecode="00:01:00.000", fps=1.0).frame_num == 60


def test_get_seconds():
    """Test FrameTimecode get_seconds() method."""
    assert FrameTimecode(timecode=1, fps=1.0).seconds, pytest.approx(1.0 / 1.0)
    assert FrameTimecode(timecode=1000, fps=60.0).seconds, pytest.approx(1000 / 60.0)
    assert FrameTimecode(timecode=1000000000, fps=29.97).seconds, pytest.approx(1000000000 / 29.97)

    assert FrameTimecode(timecode=1.0, fps=1.0).seconds, pytest.approx(1.0)
    assert FrameTimecode(timecode=1000.0, fps=60.0).seconds, pytest.approx(1000.0)
    assert FrameTimecode(timecode=1000000000.0, fps=29.97).seconds, pytest.approx(1000000000.0)

    assert FrameTimecode(timecode="00:00:02.0000", fps=1.0).seconds, pytest.approx(2.0)
    assert FrameTimecode(timecode="00:00:00.5", fps=10.0).seconds, pytest.approx(0.5)
    assert FrameTimecode(timecode="00:00:01", fps=10.0).seconds, pytest.approx(1.0)
    assert FrameTimecode(timecode="00:01:00.000", fps=1.0).seconds, pytest.approx(60.0)


@pytest.mark.parametrize(
    "timecode,expected",
    [("00:00:10", 10.0), ("1:05", 65.0), ("01:00:00", 3600.0), ("00:00:10.5", 10.5)],
)
def test_timecode_string_seconds_is_float(timecode: str, expected: float):
    """Whole-second timecode strings give float seconds, which read back as seconds."""
    time = FrameTimecode(timecode, fps=25.0)
    assert isinstance(time.seconds, float)
    assert time.seconds == pytest.approx(expected)
    assert FrameTimecode(time.seconds, fps=25.0) == time


def test_get_timecode():
    """Test FrameTimecode get_timecode() method."""
    assert FrameTimecode(timecode=1.0, fps=1.0).get_timecode() == "00:00:01.000"
    assert FrameTimecode(timecode=60.117, fps=60.0).get_timecode() == "00:01:00.117"
    # 29.97 snaps to exact NTSC Fraction(30000, 1001); 3600.234s lands on the nearest
    # NTSC frame at ~01:00:00.230 rather than the lossy-float result of "01:00:00.234".
    assert FrameTimecode(timecode=3600.234, fps=29.97).get_timecode() == "01:00:00.230"

    assert FrameTimecode(timecode="00:00:02.0000", fps=1.0).get_timecode() == "00:00:02.000"
    assert FrameTimecode(timecode="00:00:00.5", fps=10.0).get_timecode() == "00:00:00.500"
    # If a value is provided in seconds, we store that value internally now.
    assert (
        FrameTimecode(timecode="00:00:01.501", fps=10.0).get_timecode(nearest_frame=False)
        == "00:00:01.501"
    )
    assert (
        FrameTimecode(timecode="00:00:01.501", fps=10.0).get_timecode(nearest_frame=True)
        == "00:00:01.500"
    )


def test_equality():
    """Test FrameTimecode equality (==, __eq__) operator."""
    x = FrameTimecode(timecode=1.0, fps=10.0)
    assert x == x
    assert x == FrameTimecode(timecode=1.0, fps=10.0)
    assert x == FrameTimecode(timecode=1.0, fps=10.0)
    assert x == FrameTimecode(timecode=1.0, fps=Fraction(10, 1))
    assert x != FrameTimecode(timecode=10.0, fps=10.0)
    assert x != FrameTimecode(timecode=10.0, fps=10.0)
    assert x != FrameTimecode(timecode=10.0, fps=Fraction(100, 10))
    assert x == FrameTimecode(x)
    assert x == FrameTimecode(1.0, x)
    assert x == FrameTimecode(10, x)
    assert x == "00:00:01"
    assert x == "00:00:01.0"
    assert x == "00:00:01.00"
    assert x == "00:00:01.000"
    assert x == "00:00:01.0000"
    assert x == "00:00:01.00000"
    assert x == 10
    assert x == 1.0

    with pytest.raises(ValueError):
        assert x == "0x"
    with pytest.raises(ValueError):
        assert x == "x00:00:00.000"
    with pytest.raises(TypeError):
        assert x == [0]
    with pytest.raises(TypeError):
        assert x == (0,)
    with pytest.raises(TypeError):
        assert x == [0, 1, 2, 3]
    with pytest.raises(TypeError):
        assert x == {0: 0}

    assert FrameTimecode(timecode="00:00:00.5", fps=10.0) == "00:00:00.500"
    assert FrameTimecode(timecode="00:00:01.500", fps=10.0) == "00:00:01.500"


def test_addition():
    """Test FrameTimecode addition (+/+=, __add__/__iadd__) operator."""
    x = FrameTimecode(timecode=1.0, fps=10.0)
    assert x + 1 == FrameTimecode(timecode=1.1, fps=10.0)
    assert x + 1 == FrameTimecode(1.1, x)
    assert x + 10 == "00:00:02.000", str(x + 10)
    assert x + 10 == 20
    assert x + 10 == 2.0
    assert x + 10 == "00:00:02.000"


def test_subtraction():
    """Test FrameTimecode subtraction (-/-=, __sub__) operator."""
    x = FrameTimecode(timecode=1.0, fps=10.0)
    assert (x - 1) == FrameTimecode(timecode=0.9, fps=10.0)
    assert x - 2 == FrameTimecode(0.8, x)
    assert x - 10 == FrameTimecode(0.0, x)
    # TODO(v1.0): Allow negative values. For now we clamp.
    assert x - 11 == FrameTimecode(0.0, x)
    assert x - 100 == FrameTimecode(0.0, x)
    assert x - 1.0 == FrameTimecode(0.0, x)
    assert x - 100.0 == FrameTimecode(0.0, x)
    assert x - 1 == FrameTimecode(timecode=0.9, fps=10.0)
    assert FrameTimecode("00:00:00.000", fps=20.0) == x - 10


@pytest.mark.parametrize(
    "frame_num,fps", [(1, 1.0), (61, 14.0), (29, 25.0), (126, Fraction(24000, 1001))]
)
def test_identity(frame_num, fps):
    """Test FrameTimecode values, when used in init return the same values"""
    frame_time_code = FrameTimecode(frame_num, fps=fps)
    assert FrameTimecode(frame_time_code) == frame_time_code
    assert FrameTimecode(frame_time_code.frame_num, fps=fps) == frame_time_code
    assert FrameTimecode(frame_time_code.seconds, fps=fps) == frame_time_code
    assert FrameTimecode(frame_time_code.get_timecode(), fps=fps) == frame_time_code


def test_precision():
    """Test rounding and precision, which has implications for rounding behavior."""

    fps = 1000.0

    assert FrameTimecode(110, fps).get_timecode(precision=2, use_rounding=True) == "00:00:00.11"
    assert FrameTimecode(110, fps).get_timecode(precision=2, use_rounding=False) == "00:00:00.11"
    assert FrameTimecode(110, fps).get_timecode(precision=1, use_rounding=True) == "00:00:00.1"
    assert FrameTimecode(110, fps).get_timecode(precision=1, use_rounding=False) == "00:00:00.1"
    assert FrameTimecode(110, fps).get_timecode(precision=0, use_rounding=True) == "00:00:00"
    assert FrameTimecode(110, fps).get_timecode(precision=0, use_rounding=False) == "00:00:00"

    assert FrameTimecode(990, fps).get_timecode(precision=2, use_rounding=True) == "00:00:00.99"
    assert FrameTimecode(990, fps).get_timecode(precision=2, use_rounding=False) == "00:00:00.99"
    assert FrameTimecode(990, fps).get_timecode(precision=1, use_rounding=True) == "00:00:01.0"
    assert FrameTimecode(990, fps).get_timecode(precision=1, use_rounding=False) == "00:00:00.9"
    assert FrameTimecode(990, fps).get_timecode(precision=0, use_rounding=True) == "00:00:01"
    assert FrameTimecode(990, fps).get_timecode(precision=0, use_rounding=False) == "00:00:00"


def test_precision_truncation():
    """Truncating must drop the extra digits, never round up into the last digit that is kept."""
    # 1.99996667s, e.g. a frame position from a 90 kHz time base.
    tc = FrameTimecode(Timecode(pts=179997, time_base=Fraction(1, 90000)), Fraction(30000, 1001))
    assert tc.get_timecode(precision=3, use_rounding=False) == "00:00:01.999"
    assert tc.get_timecode(precision=2, use_rounding=False) == "00:00:01.99"
    assert tc.get_timecode(precision=0, use_rounding=False) == "00:00:01"
    assert tc.get_timecode(precision=3, use_rounding=True) == "00:00:02.000"

    # Frame 911 is at 37.996s.
    tc = FrameTimecode(911, Fraction(24000, 1001))
    assert tc.get_timecode(precision=1, use_rounding=False) == "00:00:37.9"
    assert tc.get_timecode(precision=1, use_rounding=True) == "00:00:38.0"

    tc = FrameTimecode(59.99996, 24.0)
    assert tc.get_timecode(use_rounding=False, nearest_frame=False) == "00:00:59.999"

    # Float error must not truncate exact values down, e.g. 504 / (24000 / 1001) == 21.021.
    tc = FrameTimecode(504, Fraction(24000, 1001))
    assert tc.get_timecode(precision=3, use_rounding=False) == "00:00:21.021"
    tc = FrameTimecode(61.29, 24.0)
    assert tc.get_timecode(precision=2, use_rounding=False, nearest_frame=False) == "00:01:01.29"


def test_precision_truncation_matches_exact_arithmetic():
    """Truncation must give the exact answer at any precision, including large timestamps."""
    # Float error is larger for big values at high precision: 8192.826s at 1/1000 time base.
    tc = FrameTimecode(Timecode(pts=8192826, time_base=Fraction(1, 1000)), Fraction(30000, 1001))
    assert tc.get_timecode(precision=3, use_rounding=False) == "02:16:32.826"
    assert tc.get_timecode(precision=6, use_rounding=False) == "02:16:32.826000"

    def exact(secs: Fraction, precision: int) -> str:
        units = math.floor(secs * 10**precision)
        secs, fraction = divmod(units, 10**precision)
        hrs, secs = divmod(secs, 3600)
        mins, secs = divmod(secs, 60)
        return f"{hrs:02d}:{mins:02d}:{secs:02d}" + (
            f".{fraction:0{precision}d}" if precision else ""
        )

    rng = random.Random(0)
    precisions = (0, 1, 3, 6)
    for time_base in (
        Fraction(1, 1000),
        Fraction(1, 90000),
        Fraction(1, 24000),
        Fraction(1001, 30000),
    ):
        for _ in range(500):
            pts = rng.randrange(0, 400_000_000)
            tc = FrameTimecode(Timecode(pts=pts, time_base=time_base), Fraction(30000, 1001))
            for precision in precisions:
                assert tc.get_timecode(precision=precision, use_rounding=False) == exact(
                    pts * time_base, precision
                ), (pts, time_base, precision)

    # Frame number timecodes.
    for fps in (Fraction(24000, 1001), Fraction(30000, 1001), Fraction(25)):
        for _ in range(500):
            frame = rng.randrange(0, 10_000_000)
            tc = FrameTimecode(frame, fps)
            for precision in precisions:
                assert tc.get_timecode(precision=precision, use_rounding=False) == exact(
                    Fraction(frame) / fps, precision
                ), (frame, fps, precision)


def test_negative_time_is_shown_as_zero():
    """A negative PTS gives a zero timecode, whether rounding or truncating."""
    tc = FrameTimecode(Timecode(pts=-1, time_base=Fraction(1, 1000)), Fraction(30000, 1001))
    assert tc.get_timecode(use_rounding=False) == "00:00:00.000"
    assert tc.get_timecode(use_rounding=True) == "00:00:00.000"
    tc = FrameTimecode(Timecode(pts=-4_000_000, time_base=Fraction(1, 1000)), Fraction(30000, 1001))
    assert tc.get_timecode(use_rounding=False) == "00:00:00.000"
    assert tc.get_timecode(use_rounding=True) == "00:00:00.000"


@pytest.mark.parametrize("use_rounding", [True, False])
def test_negative_precision_is_rejected(use_rounding: bool):
    """A negative precision gives a clear error, whether rounding or truncating."""
    tc = FrameTimecode(10, 24.0)
    with pytest.raises(ValueError, match="precision must not be negative"):
        tc.get_timecode(precision=-1, use_rounding=use_rounding)


def test_rational_framerate_precision():
    """Rational framerates should round-trip frame/second conversions without drift."""
    fps = Fraction(24000, 1001)
    # Verify that frame_num round-trips through seconds without drift over many frames.
    for frame in [0, 1, 100, 1000, 10000, 100000]:
        tc = FrameTimecode(frame, fps)
        assert tc.frame_num == frame, f"Frame {frame} drifted to {tc.frame_num}"


def test_ntsc_framerate_detection():
    """Common NTSC framerates should be detected from float values."""
    assert framerate_to_fraction(23.976023976023978) == Fraction(24000, 1001)
    assert framerate_to_fraction(29.97002997002997) == Fraction(30000, 1001)
    assert framerate_to_fraction(59.94005994005994) == Fraction(60000, 1001)
    assert framerate_to_fraction(119.88011988011988) == Fraction(120000, 1001)
    assert framerate_to_fraction(24.0) == Fraction(24, 1)
    assert framerate_to_fraction(30.0) == Fraction(30, 1)
    assert framerate_to_fraction(60.0) == Fraction(60, 1)
    assert framerate_to_fraction(25.0) == Fraction(25, 1)


def test_frame_timecode_converts_ntsc_float_fps():
    """End-to-end: passing a float NTSC rate into the FrameTimecode constructor must yield
    the exact Fraction representation, not the lossy float. This is the user-facing entry
    point most users hit (e.g. when a backend hands them `cap.get(CAP_PROP_FPS)`)."""
    expected = {
        23.976: Fraction(24000, 1001),
        29.97: Fraction(30000, 1001),
        59.94: Fraction(60000, 1001),
    }
    for fps_float, fps_exact in expected.items():
        tc = FrameTimecode(0, fps_float)
        assert tc.frame_rate == fps_exact, (
            f"FrameTimecode(0, {fps_float}) produced {tc.frame_rate}, expected {fps_exact}"
        )
        assert isinstance(tc.frame_rate, Fraction)


class _StubRational:
    """Minimal `numbers.Rational` that only exposes numerator/denominator, mirroring
    `av.AVRational` from PyAV 19+ (which has no `__int__`, `__round__`, or `__floor__`)."""

    def __init__(self, numerator: int, denominator: int):
        self.numerator = numerator
        self.denominator = denominator


numbers.Rational.register(_StubRational)


def test_frame_timecode_accepts_rational_fps():
    tc = FrameTimecode(0, _StubRational(24000, 1001))  # type: ignore[arg-type]
    assert isinstance(tc.frame_rate, Fraction)
    assert tc.frame_rate == Fraction(24000, 1001)


def test_frame_timecode_rejects_integral_fps():
    """`int`/`bool` are also `numbers.Rational` - these must raise TypeError so a misplaced
    frame *count* is never silently used as a frame *rate*."""
    with pytest.raises(TypeError):
        FrameTimecode(0, 30)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        FrameTimecode(0, True)  # type: ignore[arg-type]


def test_timecode_normalizes_rational_time_base():
    tc = Timecode(pts=1001, time_base=_StubRational(1, 30000))  # type: ignore[arg-type]
    assert isinstance(tc.time_base, Fraction)
    assert tc.time_base == Fraction(1, 30000)
    assert tc.seconds == pytest.approx(1001 / 30000)


def test_timecode_arithmetic_mixed_time_base():
    """Arithmetic with FrameTimecodes using different time_bases should work."""
    fps = Fraction(24000, 1001)
    # Timecode with time_base 1/24000 (from PyAV)
    tc_pyav = FrameTimecode(timecode=Timecode(pts=1001, time_base=Fraction(1, 24000)), fps=fps)
    # Timecode with time_base 1/1000000 (from OpenCV microseconds)
    tc_cv2 = FrameTimecode(timecode=Timecode(pts=41708, time_base=Fraction(1, 1000000)), fps=fps)
    # Both represent approximately 1 frame duration. Addition/subtraction shouldn't raise.
    result = tc_pyav + tc_cv2
    assert result.seconds > 0
    result = tc_pyav - tc_cv2
    assert result.seconds >= 0  # Clamped to 0 if negative


def test_timecode_frame_num_for_vfr():
    """frame_num should return approximate values for Timecode-backed objects without warning."""
    fps = Fraction(24000, 1001)
    tc = FrameTimecode(timecode=Timecode(pts=1001, time_base=Fraction(1, 24000)), fps=fps)
    # Should not raise or warn - just return the approximate frame number.
    assert tc.frame_num == 1


def test_arithmetic_with_bare_timecode():
    """`FrameTimecode` arithmetic should accept a bare :class:`Timecode` operand by treating
    it as an absolute time in seconds."""
    fps = 30.0
    base = FrameTimecode(timecode=10, fps=fps)  # 10 frames @ 30fps == ~0.333s
    # 1/30s expressed in a 1/1000 time base is pts=33 (rounded).
    one_frame_at_30 = Timecode(pts=33, time_base=Fraction(1, 1000))

    plus = base + one_frame_at_30
    assert plus.frame_num == 11

    minus = base - one_frame_at_30
    assert minus.frame_num == 9

    # Reverse direction: a Timecode-backed FrameTimecode plus a bare Timecode.
    pts_base = FrameTimecode(timecode=Timecode(pts=1, time_base=Fraction(1, 1000)), fps=fps)
    pts_plus = pts_base + Timecode(pts=2, time_base=Fraction(1, 1000))
    assert pts_plus.seconds == pytest.approx(0.003)


def test_comparisons_with_bare_timecode():
    """`FrameTimecode` comparison operators should accept a bare :class:`Timecode` operand."""
    fps = 30.0
    half_second_frame = FrameTimecode(timecode=15, fps=fps)
    half_second_tc = Timecode(pts=500, time_base=Fraction(1, 1000))
    one_second_tc = Timecode(pts=1000, time_base=Fraction(1, 1000))

    assert half_second_frame == half_second_tc
    assert half_second_frame != one_second_tc
    assert half_second_frame < one_second_tc
    assert half_second_frame <= half_second_tc
    assert one_second_tc != half_second_frame  # reflected via __ne__
    assert FrameTimecode(timecode=30, fps=fps) > half_second_tc
    assert FrameTimecode(timecode=15, fps=fps) >= half_second_tc


def test_exact_comparison_same_rate():
    """Timecode-backed instances with the same rate compare by exact PTS, not rounded frame
    numbers. pts=999 and pts=1001 @ time_base 1/1000 both round to frame 30 @ 30fps, but
    represent different presentation times."""
    fps = Fraction(30, 1)
    a = FrameTimecode(timecode=Timecode(pts=999, time_base=Fraction(1, 1000)), fps=fps)
    b = FrameTimecode(timecode=Timecode(pts=1001, time_base=Fraction(1, 1000)), fps=fps)
    assert a.frame_num == b.frame_num == 30  # Rounding collides...
    assert a != b  # ...but exact times differ.
    assert not (a == b)  # noqa: SIM201 - deliberately exercises __eq__, not just __ne__.
    assert a < b and a <= b
    assert b > a and b >= a
    assert not (a > b) and not (a >= b)
    # Hash may still collide (frame_num-based); that is legal since a != b.
    assert hash(a) == hash(b)
    # Sets/sorting now distinguish and correctly order the two times.
    assert len({a, b}) == 2
    assert sorted([b, a]) == [a, b]


def test_exact_equality_across_time_base_representations():
    """Equal exact times expressed in different time bases are equal, and hashes agree."""
    fps = Fraction(30, 1)
    a = FrameTimecode(timecode=Timecode(pts=500, time_base=Fraction(1, 1000)), fps=fps)
    b = FrameTimecode(timecode=Timecode(pts=1000, time_base=Fraction(1, 2000)), fps=fps)
    assert a == b and not (a != b)  # noqa: SIM202 - deliberately exercises both operators.
    assert a <= b and a >= b
    assert not (a < b) and not (a > b)
    assert hash(a) == hash(b)
    assert len({a, b}) == 1


def test_exact_comparison_requires_same_rate():
    """Timecode-backed instances with DIFFERENT rates keep legacy frame-number comparison."""
    a = FrameTimecode(timecode=Timecode(pts=999, time_base=Fraction(1, 1000)), fps=30.0)
    b = FrameTimecode(timecode=Timecode(pts=1001, time_base=Fraction(1, 1000)), fps=30.0)
    c = FrameTimecode(b, fps=Fraction(30000, 1001))  # Same time as b, different rate.
    # Cross-rate falls back to frame_num comparison:
    assert (a == c) == (a.frame_num == c.frame_num)
    # Same-rate pair still compares exactly:
    assert a != b


def test_cross_rate_frame_number_equality_unchanged():
    """Legacy behavior pinned: rated, non-Timecode-backed instances with different rates still
    compare by frame number."""
    assert FrameTimecode(timecode=100, fps=25.0) == FrameTimecode(timecode=100, fps=30.0)


def test_mixed_representation_comparison_unchanged():
    """Timecode-backed vs frame-backed comparison still uses frame numbers."""
    fps = Fraction(24000, 1001)
    vfr = FrameTimecode(timecode=Timecode(pts=1001, time_base=Fraction(1, 24000)), fps=fps)
    assert vfr.frame_num == 1
    assert vfr == FrameTimecode(timecode=1, fps=fps)


def test_min_scene_len_accepts_timecode_like():
    """Detector ``min_scene_len`` and FlashFilter ``length`` should accept any TimecodeLike,
    including :class:`FrameTimecode` / :class:`Timecode`."""
    from scenedetect.detectors import ContentDetector

    # FlashFilter: int, float, str, FrameTimecode, Timecode all valid.
    FlashFilter(mode=FlashFilter.Mode.MERGE, length=15)
    FlashFilter(mode=FlashFilter.Mode.MERGE, length=0.5)
    FlashFilter(mode=FlashFilter.Mode.MERGE, length="00:00:00.500")
    FlashFilter(mode=FlashFilter.Mode.MERGE, length=FrameTimecode(timecode=15, fps=30.0))
    FlashFilter(
        mode=FlashFilter.Mode.MERGE,
        length=Timecode(pts=500, time_base=Fraction(1, 1000)),
    )

    # ContentDetector: same.
    ContentDetector(min_scene_len=FrameTimecode(timecode=15, fps=30.0))
    ContentDetector(min_scene_len=Timecode(pts=500, time_base=Fraction(1, 1000)))


# FlashFilter NTSC regression tests (#577). An integer `length` (frames) was converted to seconds
# with `length / float(frame_rate)`, which can land one ulp above the true value at NTSC rates, so
# a gap of exactly N frames failed the `>=` check and the cut was dropped. These tests feed
# FlashFilter the exact positions a backend reports for an NTSC stream (no video file needed).
NTSC_RATES = (
    Fraction(30000, 1001),
    Fraction(60000, 1001),
)


def _ntsc_pts_position(frame: int, fps: Fraction) -> FrameTimecode:
    """Position of `frame` as a PTS-exact backend (e.g. PyAV) reports it.

    For an NTSC rate ``num/1001`` with ``time_base = 1/num`` each frame advances exactly ``1001``
    PTS units.
    """
    return FrameTimecode(Timecode(pts=frame * 1001, time_base=Fraction(1, fps.numerator)), fps)


def _ntsc_microsecond_position(frame: int, fps: Fraction) -> FrameTimecode:
    """Position of `frame` as the OpenCV backend reports it, rounded to whole microseconds."""
    us = round(frame * 1_000_000 / fps)
    return FrameTimecode(Timecode(pts=us, time_base=Fraction(1, 1_000_000)), fps)


@pytest.mark.parametrize("fps", NTSC_RATES)
@pytest.mark.parametrize("mode", [FlashFilter.Mode.MERGE, FlashFilter.Mode.SUPPRESS])
def test_flashfilter_emits_cut_every_n_frames_at_ntsc(fps: Fraction, mode: FlashFilter.Mode):
    """A cut exactly `length` frames after the previous one is kept at NTSC rates."""
    flash_filter = FlashFilter(mode=mode, length=15)
    emitted = []
    for frame in range(300):
        position: ty.Any = _ntsc_pts_position(frame, fps)
        above_threshold = frame > 0 and frame % 15 == 0
        emitted += flash_filter.filter(position, above_threshold=above_threshold)
    assert [t.frame_num for t in emitted] == list(range(15, 300, 15))


@pytest.mark.parametrize("fps", NTSC_RATES)
@pytest.mark.parametrize("mode", [FlashFilter.Mode.MERGE, FlashFilter.Mode.SUPPRESS])
def test_flashfilter_keeps_cuts_on_microsecond_positions(fps: Fraction, mode: FlashFilter.Mode):
    """OpenCV rounds positions to microseconds, so an N-frame gap can be 1 us short of N / fps.

    With min_scene_len=17 on 29.97 fps (the example in #577) cuts were dropped.
    """
    flash_filter = FlashFilter(mode=mode, length=17)
    emitted = []
    for frame in range(17 * 20):
        position: ty.Any = _ntsc_microsecond_position(frame, fps)
        above_threshold = frame > 0 and frame % 17 == 0
        emitted += flash_filter.filter(position, above_threshold=above_threshold)
    assert [t.frame_num for t in emitted] == list(range(17, 17 * 20, 17))


@pytest.mark.parametrize("fps", NTSC_RATES)
def test_flashfilter_keeps_exact_gap_at_ntsc(fps: Fraction):
    """The exact N-frame gap must satisfy the minimum-length check at NTSC rates."""
    gap = _ntsc_pts_position(115, fps) - _ntsc_pts_position(100, fps)
    assert gap.frame_num == 15
    assert gap >= 15


def test_get_framerate():
    """`get_framerate()` emits one warning and preserves its legacy float return value."""
    tc = FrameTimecode(timecode=0, fps=30.0)

    with pytest.warns(DeprecationWarning, match="frame_rate") as warning_info:
        frame_rate = tc.get_framerate()

    assert len(warning_info) == 1
    assert frame_rate == 30.0
    assert isinstance(frame_rate, float)


#
# Compatibility shim (v0.8)
#


@pytest.mark.parametrize("module", ["scenedetect", "scenedetect.common"])
@pytest.mark.parametrize("name", ["FrameTimecode", "TimecodePair"])
def test_shim_import_warns(module: str, name: str):
    """The old names must still be available, with a deprecation warning."""
    with pytest.warns(DeprecationWarning, match=name):
        assert getattr(importlib.import_module(module), name) is not None


def test_shim_import_package_does_not_warn():
    """Code that does not use the old names must not get a warning."""
    code = "import scenedetect, scenedetect.common; scenedetect.detect"
    subprocess.run([sys.executable, "-W", "error::DeprecationWarning", "-c", code], check=True)


def test_shim_with_frame_position():
    """`FrameTimecode` must work together with the positions that PySceneDetect returns."""
    position = FramePosition(Timecode(pts=50, time_base=Fraction(1, 25)), frame_number=50)
    timecode = FrameTimecode("00:00:01.000", 25.0)
    assert timecode < position and position > timecode
    assert timecode <= position and position >= timecode
    assert position == FrameTimecode(50, 25.0) and position != timecode
    assert (position + timecode).seconds == pytest.approx(3.0)
    assert (position - timecode).seconds == pytest.approx(1.0)
    assert (timecode + position).seconds == pytest.approx(3.0)
    assert FrameTimecode(position, 25.0).frame_num == 50


@pytest.mark.parametrize(
    "value, expected",
    [
        # The result is 1 ms before the frame.
        (15, Fraction(499, 1000)),
        ("15", Fraction(499, 1000)),
        (0, Fraction(0)),
        (1.5, Fraction(1499, 1000)),
        ("00:00:01.500", Fraction(1499, 1000)),
        (Timecode(pts=3, time_base=Fraction(1, 2)), Fraction(1499, 1000)),
    ],
)
def test_shim_as_input(value: TimecodeLike, expected: Fraction):
    """A `FrameTimecode` input is always a time in the source, as in v0.7."""
    assert parse_frame_or_time(FrameTimecode(value, 30.0)) == expected
    assert type(parse_frame_or_time(FrameTimecode(value, 30.0))) is type(expected)


def test_shim_duration_accessors():
    """The difference between two positions must have the v0.7 accessors."""
    duration = FrameDuration(frames=36, elapsed=Fraction(3, 2))
    with pytest.warns(DeprecationWarning, match="elapsed"):
        assert duration.get_seconds() == duration.seconds == 1.5
    with pytest.warns(DeprecationWarning, match="frames"):
        assert duration.get_frames() == duration.frame_num == 36
    assert duration.get_timecode() == str(duration) == "00:00:01.500"


def test_shim_position_arithmetic():
    """Adding a value to a position, or subtracting one from it, must work as in v0.7."""
    rate = Fraction(25)
    timecode = Timecode(pts=50, time_base=1 / rate)
    position = FramePosition(timecode, frame_number=50, frame_rate=rate)
    for value in (10, 0.4, "00:00:00.400", Timecode(pts=2, time_base=Fraction(1, 5))):
        with pytest.warns(DeprecationWarning, match="FramePosition"):
            assert (position + value).frame_num == 60
        with pytest.warns(DeprecationWarning, match="FramePosition"):
            assert (position - value).frame_num == 40
    assert FrameTimecode(position).frame_rate == rate
    # Subtracting a position still gives a duration.
    assert isinstance(position - position, FrameDuration)


def test_shim_position_without_frame_rate():
    """Arithmetic needs a frame rate, but the frame rate is not part of the position's identity."""
    timecode = Timecode(pts=50, time_base=Fraction(1, 25))
    position = FramePosition(timecode, frame_number=50)
    with pytest.raises(TypeError):
        position + 10
    with pytest.raises(TypeError):
        position - 10
    with pytest.raises(TypeError):
        FrameTimecode(position)
    with_rate = FramePosition(timecode, frame_number=50, frame_rate=Fraction(25))
    assert position == with_rate and hash(position) == hash(with_rate)


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
def test_shim_scene_list_has_frame_rate(test_video_file: str, backend: str):
    """Every position in a scene list must have the frame rate of the video."""
    with open_video(test_video_file, backend=backend) as video:
        scene_manager = SceneManager()
        scene_manager.add_detector(ContentDetector())
        scene_manager.detect_scenes(video, end_time=8.0)
        scenes = scene_manager.get_scene_list(start_in_scene=True)
        assert len(scenes) > 1
        assert all(p.frame_rate == video.frame_rate for scene in scenes for p in scene)


#
# Code from v0.7. The expected values are the results from v0.7.
#


@pytest.fixture(scope="module")
def v07_scenes():
    return detect("tests/resources/goldeneye.mp4", ContentDetector(), end_time=20.0)


def test_v07_duration_comparisons(v07_scenes):
    start, end = v07_scenes[1]
    duration = end - start
    assert duration > 1.0 and duration >= 15 and duration < "00:00:06" and duration <= 120
    assert duration == 120 and duration != 121 and duration < FrameTimecode("6s", 24.0)
    assert not duration < duration and duration <= duration
    longest = max(v07_scenes, key=lambda scene: scene[1] - scene[0])
    assert longest[1] - longest[0] == max(b - a for a, b in v07_scenes)


def test_v07_duration_arithmetic(v07_scenes):
    start, end = v07_scenes[1]
    rate = start.frame_rate
    total = sum((b - a for a, b in v07_scenes), FrameTimecode(0, rate))
    assert total.seconds == pytest.approx(v07_scenes[-1][1].seconds, abs=0.001)
    assert (start + (end - start)).get_timecode() == end.get_timecode()
    assert (end - (end - start)).get_timecode() == start.get_timecode()
    assert ((end - start) + 10).frame_num == 130
    assert int(end - start) == 120 and float(end - start) == pytest.approx(5.005)
    assert FrameTimecode(100, start).frame_rate == rate


def test_v07_custom_detector_comparison(v07_scenes):
    start, end = v07_scenes[1]
    for min_scene_len in (15, 0.6, "0.6s", FrameTimecode(15, 24.0)):
        assert end - start >= min_scene_len


@pytest.mark.parametrize("shorten", [False, True])
def test_v07_scene_list_with_frame_timecode(v07_scenes, tmp_path: Path, shorten: bool):
    """Output functions must accept scenes that contain `FrameTimecode` objects."""
    scenes: ty.Any
    if shorten:
        scenes = [(start, end - 1) for start, end in v07_scenes]
    else:
        rate = v07_scenes[0][0].frame_rate
        scenes = [(FrameTimecode(0, rate), FrameTimecode(50, rate))]
    path = tmp_path / "scenes.csv"
    with open(path, "w") as output:
        write_scene_list(output, scenes)
    rows = path.read_text().splitlines()
    assert len(rows) == len(scenes) + 2
    # Columns: scene number, start frame/timecode/seconds, end frame/timecode/seconds, ...
    assert rows[2].split(",")[1] == "1" and rows[2].split(",")[4] == ("89" if shorten else "50")
    write_scene_list_html(str(tmp_path / "scenes.html"), scenes)
    with open_video("tests/resources/goldeneye.mp4") as video:
        images = save_images(scenes, video, num_images=1, output_dir=tmp_path)
    assert len(images) == len(scenes)


def test_v07_positions_as_inputs(v07_scenes):
    start = v07_scenes[1][0]
    with open_video("tests/resources/goldeneye.mp4") as video:
        video.seek(start)
        video.read()
        assert video.position is not None
        assert video.position.seconds == pytest.approx(start.seconds, abs=0.001)
    scenes = detect(
        "tests/resources/goldeneye.mp4",
        ContentDetector(),
        start_time=start,
        end_time=v07_scenes[3][0],
    )
    assert [scene[0].get_timecode() for scene in scenes] == ["00:00:03.754", "00:00:08.759"]


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
@pytest.mark.parametrize("path", ["goldeneye.mp4", "testvideo.mp4"])
def test_v07_end_time_after_seek(path: str, backend: str):
    """A `FrameTimecode` end is a position in the source, also after a seek."""
    with open_video(f"tests/resources/{path}", backend=backend) as video:
        base = video.base_timecode
        video.seek(base + 100)
        scene_manager = SceneManager()
        scene_manager.add_detector(ContentDetector())
        assert scene_manager.detect_scenes(video, end_time=base + 200) == 100


def test_v07_stats_manager_keys(tmp_path: Path):
    stats = StatsManager()
    stats.register_metrics(["value"])
    stats.set_metrics(FrameTimecode(5, 24.0), {"value": 1.0})
    assert stats.metrics_exist(5, ["value"])
    assert stats.get_metrics(FrameTimecode(5, 24.0), ["value"]) == [1.0]
    path = tmp_path / "stats.csv"
    stats.save_to_csv(path)
    assert path.read_text().splitlines()[-1].split(",")[0] == "6"
    with pytest.warns(DeprecationWarning, match="base_timecode"):
        StatsManager(FrameTimecode(0, 24.0))


def test_v07_position_comparisons(v07_scenes):
    start: ty.Any = v07_scenes[1][0]
    assert start.frame_number == 90
    assert start < 100 and start >= 90 and start > 1.5 and start <= "00:00:04"
    assert start == FrameTimecode(90, start.frame_rate)
    assert start != 91 and start == 90
    assert v07_scenes[0][0] <= start <= start and start >= v07_scenes[0][0]
    with pytest.warns(DeprecationWarning, match="Comparing a FramePosition"):
        assert start != 0
    assert start != None and start != ["not", "a", "time"]  # noqa: E711


def test_v07_equal_frame_rate(v07_scenes):
    start = v07_scenes[1][0]
    assert FrameTimecode(0, start.frame_rate).equal_frame_rate(start)
    assert start.equal_frame_rate(FrameTimecode(0, start.frame_rate))
    assert not start.equal_frame_rate(25.0)


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
def test_v07_seek_is_a_time_on_vfr_video(backend: str):
    """`FrameTimecode(240, 24)` is a time of 10 seconds, not frame 240 of a VFR video."""
    with open_video("tests/resources/goldeneye-vfr.mp4", backend=backend) as video:
        video.seek(video.base_timecode + 10.0)
        video.read()
        assert video.position is not None
        assert video.position.seconds == pytest.approx(10.01, abs=0.05)


def test_v07_minimum_length_is_a_time():
    """15 frames at 30 FPS is 0.5 seconds, which is 30 frames at 60 FPS."""
    flash_filter = FlashFilter(FlashFilter.Mode.SUPPRESS, length=FrameTimecode(15, 30.0))
    cuts = [15, 30, 45, 60]
    emitted = []
    for frame in range(70):
        position: ty.Any = FrameTimecode(frame, 60.0)
        emitted += flash_filter.filter(position, above_threshold=frame in cuts)
    assert [position.frame_number for position in emitted] == [30, 60]


def test_v07_duration_as_input(v07_scenes):
    start, end = v07_scenes[1]
    assert parse_frame_or_time(end - start) == (end - start).elapsed
    assert ContentDetector(min_scene_len=end - start)


def test_v07_edl_without_frame_rate(v07_scenes, tmp_path: Path):
    write_scene_list_edl(tmp_path / "new.edl", v07_scenes, frame_rate=v07_scenes[0][0].frame_rate)
    with pytest.warns(DeprecationWarning, match="frame_rate"):
        write_scene_list_edl(tmp_path / "old.edl", v07_scenes)
    assert (tmp_path / "old.edl").read_text() == (tmp_path / "new.edl").read_text()


def test_v07_nearest_frame_argument(v07_scenes):
    start, end = v07_scenes[1]
    with pytest.warns(DeprecationWarning, match="nearest_frame"):
        assert start.get_timecode(nearest_frame=False) == "00:00:03.754"
    with pytest.warns(DeprecationWarning, match="nearest_frame"):
        assert (end - start).get_timecode(nearest_frame=True) == "00:00:05.005"


@pytest.mark.parametrize(
    "function", [detect, parse_frame_or_time, SceneManager.detect_scenes, FlashFilter.__init__]
)
def test_shim_type_hints(function):
    """`typing.get_type_hints()` must find all types in :data:`TimecodeLike`."""
    assert ty.get_type_hints(function)


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
def test_v07_arithmetic_with_large_time_base(backend: str):
    """This video is exactly 10 seconds long, so the time base of the end is 1 second."""
    with open_video("tests/resources/fades.mp4", backend=backend) as video:
        scene_manager = SceneManager()
        scene_manager.add_detector(ContentDetector())
        scene_manager.detect_scenes(video)
        start, end = scene_manager.get_scene_list(start_in_scene=True)[-1]
    assert end.frame_number == 250
    assert (end - 1).frame_num == 249 and (end + 1).frame_num == 251
    assert ((end - start) - 1).frame_num == 249 and ((end - start) + 1).frame_num == 251
    assert (FrameTimecode(10, 25.0) + (end - start)).frame_num == 260
    assert ((end - start) + FrameTimecode(10, 25.0)).frame_num == 260
    assert ((end - start) - FrameTimecode(10, 25.0)).frame_num == 240


def test_v07_arithmetic_at_start_of_concat():
    path = "tests/resources/goldeneye.mp4"
    with open_video([path, path]) as video:
        video.read()
        position = video.position
        assert position is not None
        assert (position + 1).frame_num == 1 and (position + 10).frame_num == 10


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
@pytest.mark.parametrize("path", ["goldeneye.mp4", "issue-236-split-copy.mkv"])
def test_v07_seek_to_each_position(path: str, backend: str):
    """A seek to a position must find the same frame if timestamps are rounded."""
    with open_video(f"tests/resources/{path}", backend=backend) as video:
        positions = []
        while len(positions) < 120 and video.read(decode=False) is not False:
            positions.append(video.position)
        assert len(positions) > 40
        for position in positions[1::17]:
            for target in (position, FrameTimecode(position)):
                video.seek(target)
                video.read(decode=False)
                assert video.position is not None
                assert video.position.timecode == position.timecode


def test_v07_accessors_on_duration(v07_scenes):
    start, end = v07_scenes[1]
    rate = start.frame_rate
    assert FrameTimecode(0, rate).equal_frame_rate(end - start)
    assert FrameTimecode(100, end - start).frame_num == 100
    assert start.equal_framerate(rate) and (end - start).framerate == pytest.approx(
        23.976, abs=0.001
    )
    assert (end - start).equal_framerate(rate) and (end - start).equal_frame_rate(rate)


def test_position_and_duration_are_not_equal_to_other_text(v07_scenes):
    start, end = v07_scenes[1]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert "text" not in [start] and "text" not in [end - start]


def test_duration_compares_with_fraction(v07_scenes):
    start, end = v07_scenes[1]
    duration = end - start
    assert duration == duration.elapsed and duration < Fraction(6) and duration >= Fraction(5)
    with pytest.raises(ValueError):
        parse_frame_or_time(FrameDuration(frames=-5, elapsed=Fraction(-1)))


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
def test_v07_minimum_length_with_rounded_timestamps(backend: str):
    """A minimum length of N frames must include a scene that has exactly N frames."""
    with open_video("tests/resources/goldeneye.mp4", backend=backend) as video:
        positions = []
        while len(positions) < 300 and video.read(decode=False) is not False:
            positions.append(video.position)
    for frames in (15, 41, 49):
        length = FrameTimecode(frames, 23.976)
        for start in range(len(positions) - frames):
            flash_filter = FlashFilter(FlashFilter.Mode.SUPPRESS, length=length)
            assert flash_filter.filter(positions[start], True) == []
            assert flash_filter.filter(positions[start + frames - 1], True) == []
            end = positions[start + frames]
            assert flash_filter.filter(end, True) == [end]


def test_v07_one_frame_at_high_frame_rate():
    assert parse_frame_or_time(FrameTimecode(1, 1000.0)) > 0


def test_v07_source_duration(tmp_path: Path):
    scenes: ty.Any = [(FrameTimecode(0, 25.0), FrameTimecode(50, 25.0))]
    size, rate = (1280, 720), Fraction(25)
    durations: list[ty.Any] = [
        Fraction(10),
        FrameTimecode(250, 25.0),
        Timecode(250, Fraction(1, 25)),
        FramePosition(Timecode(250, Fraction(1, 25)), 250, frame_rate=Fraction(25)),
    ]
    outputs = []
    for i, duration in enumerate(durations):
        fcp7, otio = tmp_path / f"{i}.xml", tmp_path / f"{i}.otio"
        write_scene_list_fcp7(fcp7, scenes, "a.mp4", rate, size, source_duration=duration)
        write_scene_list_otio(otio, scenes, "a.mp4", rate, source_duration=duration)
        outputs.append((fcp7.read_text(), otio.read_text()))
    assert outputs == [outputs[0]] * len(durations)


@pytest.mark.parametrize("backend", ["opencv", "pyav"])
@pytest.mark.parametrize("path", ["goldeneye.mp4", "issue-236-split-copy.mkv"])
def test_v07_seek_with_arithmetic_and_rounded_times(path: str, backend: str):
    """A seek must find the nearest frame, as in v0.7. The timestamps in the `mkv` file, and the
    times from `get_timecode()`, are rounded to 1 ms."""
    with open_video(f"tests/resources/{path}", backend=backend) as video:
        rate = video.frame_rate
        frames = []
        while len(frames) < 120 and video.read(decode=False) is not False:
            assert video.position is not None
            frames.append(video.position)

        def read_at(target) -> ty.Any:
            video.seek(target)
            video.read(decode=False)
            assert video.position is not None
            return video.position.timecode

        for i in range(12, len(frames) - 10, 5):
            assert read_at(frames[i] + 1) == frames[i + 1].timecode
            assert read_at(frames[i] + 10) == frames[i + 10].timecode
            assert read_at(frames[i] - 1) == frames[i - 1].timecode
            assert read_at(FrameTimecode(frames[i].get_timecode(), rate)) == frames[i].timecode
            assert read_at(FrameTimecode(frames[i].get_seconds(), rate)) == frames[i].timecode


def test_v07_end_time_from_output():
    """In the output, 00:00:08.759 is the start of scene 2, so 210 frames are before it."""
    with open_video("tests/resources/goldeneye.mp4") as video:
        scene_manager = SceneManager()
        scene_manager.add_detector(ContentDetector())
        end_time = FrameTimecode("00:00:08.759", video.frame_rate)
        assert scene_manager.detect_scenes(video, end_time=end_time) == 210


def test_v07_interval_is_exact():
    scenes: ty.Any = [(FrameTimecode(0, 25.0), FrameTimecode(6250, 25.0))]
    for interval in (0.5, FrameTimecode(0.5, 25.0), FrameTimecode("00:00:00.500", 25.0)):
        assert _get_num_images(scenes, None, interval, 1, None) == [501]


def test_v07_add_frames_as_string():
    for rate in (23.976, 24.0, 29.97, 30.0):
        timecode = FrameTimecode(Timecode(pts=0, time_base=Fraction(1, 24000)), rate)
        assert timecode + "1" == timecode + 1 and (timecode + 5) - "5" == timecode


def test_v07_duration_with_position(v07_scenes):
    start, end = v07_scenes[1]
    duration = end - start
    assert (duration + start).frame_num == end.frame_num
    assert (duration - start).frame_num == max(0, duration.frame_num - start.frame_num)


def test_v07_small_interval(tmp_path: Path):
    rate = Fraction(25)
    scene = [FramePosition(Timecode(i, 1 / rate), i, frame_rate=rate) for i in (0, 25)]
    interval = FrameTimecode(0.01, 25.0)
    with open_video("tests/resources/fades.mp4") as video:
        images = save_images(
            [(scene[0], scene[1])], video, interval=interval, max_images=3, output_dir=tmp_path
        )
    assert [len(paths) for paths in images.values()] == [3]


def test_v07_map_span():
    path = "tests/resources/fades.mp4"
    with open_video([path, path]) as video:
        assert isinstance(video, VideoStreamConcat)
        expected = video.map_span(Timecode(10, Fraction(1, 25)), Timecode(300, Fraction(1, 25)))
        assert [span.local_end.seconds for span in expected] == [10, 2]
        limits: ty.Any = (FrameTimecode(10, 25.0), FrameTimecode(300, 25.0))
        assert video.map_span(*limits) == expected
        positions = [FramePosition(Timecode(i, Fraction(1, 25)), i) for i in (10, 300)]
        assert video.map_span(positions[0], positions[1]) == expected
