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
"""``scenedetect.common`` Module

This module contains common types and functions used throughout PySceneDetect.
"""

import math
import numbers
import re
import typing as ty
import warnings
from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction

import cv2

##
## Type Aliases
##

CropRegion = tuple[int, int, int, int]
"""Type hint for rectangle of the form X0 Y0 X1 Y1 for cropping frames. Coordinates are relative
to source frame without downscaling.
"""

CutList = list["FramePosition"]
"""Type hint for a list of cuts, where each position represents the first frame of a new shot."""

FrameRate = float | Fraction
"""Type hint for a video frame rate. ``Fraction`` is the canonical exact form and should be
preferred (e.g. ``Fraction(30000, 1001)``), while ``float`` is accepted for convenience. Floats
will be converted to rationals at runtime via :func:`framerate_to_fraction`."""

SceneList = list[tuple["FramePosition", "FramePosition"]]
"""Type hint for a list of scenes in the form (start position, end position)."""

# `Timecode` is defined later in this module; using `typing.Union` with
# string forward refs is the only form that both works at the top of the file (the PEP 604 `|`
# syntax can't accept string forward refs) and supports `TimecodeLike | None` at use sites.
if ty.TYPE_CHECKING:
    TimecodeLike: ty.TypeAlias = (
        int | float | str | "Timecode" | "FramePosition" | "FrameDuration" | "FrameTimecode"
    )
else:
    # With `module`, `typing.get_type_hints()` can find the types from any module.
    TimecodeLike = ty.Union[  # noqa: UP007
        int,
        float,
        str,
        ty.ForwardRef("Timecode", module=__name__),
        ty.ForwardRef("FramePosition", module=__name__),
        ty.ForwardRef("FrameDuration", module=__name__),
        ty.ForwardRef("FrameTimecode", module="scenedetect._frame_timecode"),
    ]
"""Frame-or-time input accepted by :func:`parse_frame_or_time`: a frame number (`int`),
seconds (`float`), a frame/seconds/clock string (`str`), a :class:`Timecode`, a
:class:`FramePosition` (uses its timestamp), or a :class:`FrameDuration` (uses its elapsed time).
The deprecated `FrameTimecode` is also accepted."""

PositionPair = tuple["FramePosition", "FramePosition"]
"""Type hint for position pairs, typically representing the start/end of a scene."""

##
## Constants
##

MAX_FPS_DELTA: float = 1.0 / 1000000000.0
"""Maximum amount two framerates can differ by for equality testing. Currently 1 frame/nanosec."""

# `datetime.timedelta` does not expose seconds per minute/hour as constants, so we define our own.
_SECONDS_PER_MINUTE = 60
_SECONDS_PER_HOUR = 60 * _SECONDS_PER_MINUTE

# Tolerance for snapping a float value's framerate to an NTSC-derived rational (N * 1000/1001).
# e.g. 23.976 should be detected as 24000/1001, 29.97 should be detected as 30000/1001, etc.
_NTSC_DETECTION_TOLERANCE: float = 1e-3


##
## Helpers
##


def framerate_to_fraction(fps: "FrameRate | numbers.Rational") -> Fraction:
    """Convert a framerate value to an exact rational Fraction.

    Detects NTSC-derived framerates of the form ``N * 1000/1001`` (e.g. 23.976 -> 24000/1001,
    29.97 -> 30000/1001, 47.952 -> 48000/1001) for any positive integer ``N`` and returns
    their exact rational representation. Whole-number framerates are returned as
    ``Fraction(N, 1)``. Other values fall back to ``limit_denominator(10000)`` for a clean
    rational approximation. ``Fraction`` inputs are returned directly without conversion.
    :class:`numbers.Rational` (e.g. ``av.AVRational`` from PyAV) is converted using numerator and
    denominator.
    """
    if isinstance(fps, numbers.Rational) and not isinstance(fps, Fraction):
        fps = Fraction(int(fps.numerator), int(fps.denominator))
    if fps <= MAX_FPS_DELTA:
        raise ValueError("Framerate must be positive and greater than zero.")
    if isinstance(fps, Fraction):
        return fps
    if fps == int(fps):
        return Fraction(int(fps), 1)
    # Invert fps = N * 1000/1001 to recover N, then verify within tolerance.
    base = round(fps * 1001 / 1000)
    if base > 0 and abs(base * 1000 / 1001 - fps) < _NTSC_DETECTION_TOLERANCE:
        return Fraction(base * 1000, 1001)
    return Fraction(fps).limit_denominator(10000)


class Interpolation(Enum):
    """Interpolation method used for image resizing. Based on constants defined in OpenCV."""

    NEAREST = cv2.INTER_NEAREST
    """Nearest neighbor interpolation."""
    LINEAR = cv2.INTER_LINEAR
    """Bilinear interpolation."""
    CUBIC = cv2.INTER_CUBIC
    """Bicubic interpolation."""
    AREA = cv2.INTER_AREA
    """Pixel area relation resampling. Provides moire'-free downscaling."""
    LANCZOS4 = cv2.INTER_LANCZOS4
    """Lanczos interpolation over 8x8 neighborhood."""


@dataclass(frozen=True)
class Timecode:
    """Timing information associated with a given frame."""

    pts: int
    """Presentation timestamp of the frame in units of `time_base`."""
    time_base: Fraction
    """The base unit in which `pts` is measured."""

    def __post_init__(self):
        # Accept any rational (e.g. `av.AVRational` from PyAV 19+) but always store a `Fraction`
        # so downstream arithmetic (`round`, `int`, mixed-type operations) behaves consistently.
        time_base = self.time_base
        if isinstance(time_base, numbers.Rational) and not isinstance(time_base, Fraction):
            object.__setattr__(
                self, "time_base", Fraction(int(time_base.numerator), int(time_base.denominator))
            )

    @property
    def seconds(self) -> Fraction:
        return self.time_base * self.pts

    def get_timecode(self, precision: int = 3, use_rounding: bool = True) -> str:
        """Format the timestamp as HH:MM:SS[.nnn]."""
        if precision < 0:
            raise ValueError("precision must be non-negative")

        seconds = self.seconds
        scale = 10**precision
        scaled = abs(seconds) * scale
        units = round(scaled) if use_rounding else scaled.numerator // scaled.denominator

        whole_seconds, fraction = divmod(units, scale)
        hours, remainder = divmod(whole_seconds, _SECONDS_PER_HOUR)
        minutes, seconds_part = divmod(remainder, _SECONDS_PER_MINUTE)

        sign = "-" if seconds < 0 and units else ""
        suffix = f".{fraction:0{precision}d}" if precision else ""
        return f"{sign}{hours:02d}:{minutes:02d}:{seconds_part:02d}{suffix}"


def parse_frame_or_time(value: TimecodeLike) -> int | Fraction:
    """Parse a non-negative input, preserving frames (int) or seconds (Fraction).

    Digit-only strings denote frames. Decimal strings, seconds suffixed with ``s``,
    and ``MM:SS``/``HH:MM:SS`` strings denote seconds. A Timecode uses its exact
    ``pts * time_base``; floats use their decimal string representation. No FPS
    conversion or frame rounding is performed.

    Raises:
        TypeError: Unsupported input type (including bool).
        ValueError: Negative, non-finite, or malformed input, or invalid time base.
    """
    result: int | Fraction
    if isinstance(value, bool):
        raise TypeError("Boolean values are not frame-or-time inputs.")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Time must be finite.")
        result = Fraction(str(value))
    elif isinstance(value, Timecode):
        if value.time_base <= 0:
            raise ValueError("Time base must be positive.")
        result = value.seconds
    elif isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[0-9]+", text):
            return int(text)
        parts = text.split(":")
        if len(parts) not in (1, 2, 3):
            raise ValueError("Invalid timecode format.")
        hours = minutes = 0
        seconds_text = parts[-1]
        if len(parts) == 1:
            seconds_text = seconds_text.removesuffix("s")
        else:
            if not all(re.fullmatch(r"[0-9]+", part) for part in parts[:-1]):
                raise ValueError("Invalid timecode format.")
            hours = int(parts[0]) if len(parts) == 3 else 0
            minutes = int(parts[-2])
        if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", seconds_text):
            raise ValueError("Invalid timecode seconds.")
        seconds = Fraction(seconds_text)
        if len(parts) > 1 and (minutes >= 60 or seconds >= 60):
            raise ValueError("Timecode minutes and seconds must be less than 60.")
        result = hours * 3600 + minutes * 60 + seconds
    elif isinstance(value, FramePosition):
        # Frame numbers depend on where the stream started, but timestamps do not.
        return max(Fraction(0), value.timecode.seconds)
    elif isinstance(value, FrameDuration):
        result = Fraction(value.elapsed)
    else:
        # TODO(v0.9): Remove with the `FrameTimecode` shim.
        from scenedetect._frame_timecode import FrameTimecode

        if isinstance(value, FrameTimecode):
            return value._to_input_seconds()
        raise TypeError(f"Unsupported frame-or-time input: {type(value)}")
    if result < 0:
        raise ValueError("Frame-or-time input must be non-negative.")
    return result


_COMPARE_POSITION = "Comparing a FramePosition with a number or a string"


@dataclass(frozen=True)
class FramePosition:
    """Represents a frame's position, including its timecode and frame number.

    Ordering compares frame numbers within the same stream and numbering sequence.
    Equality uses both fields. String conversion formats the presentation timestamp.
    """

    timecode: Timecode
    frame_number: int
    frame_rate: Fraction | None = field(default=None, compare=False, repr=False, kw_only=True)
    """Nominal frame rate of the stream, if known. For VFR video this is an average. It is not part
    of the identity of the position."""

    @ty.overload
    def __sub__(self, other: "FramePosition") -> "FrameDuration": ...
    @ty.overload
    def __sub__(self, other: "int | float | str | Timecode | FrameDuration") -> "FrameTimecode": ...
    def __sub__(self, other: ty.Any) -> "FrameDuration | FrameTimecode":
        if self.frame_rate is not None and _is_legacy_operand(other):
            return self._to_frame_timecode("Subtracting a value from a FramePosition") - other
        if not isinstance(other, FramePosition):
            return NotImplemented

        frames = self.frame_number - other.frame_number
        elapsed = self.timecode.seconds - other.timecode.seconds

        if frames < 0 or elapsed < 0:
            raise ArithmeticError("Cannot subtract FramePosition objects with negative result")

        return FrameDuration(
            frames=frames, elapsed=elapsed, frame_rate=self.frame_rate or other.frame_rate
        )

    def get_timecode(
        self, precision: int = 3, use_rounding: bool = True, nearest_frame: bool | None = None
    ) -> str:
        """Return the timecode as a string in HH:MM:SS[.nnn] format. `nearest_frame` is deprecated
        and has no effect, because a position always has the exact time of its frame."""
        if nearest_frame is not None:
            _warn_unused("nearest_frame")
        return self.timecode.get_timecode(precision=precision, use_rounding=use_rounding)

    @property
    def pts(self) -> int:
        """Presentation timestamp in units of time_base."""
        return self.timecode.pts

    @property
    def time_base(self) -> Fraction:
        """Timestamp unit expressed in seconds."""
        return self.timecode.time_base

    def __str__(self) -> str:
        return self.timecode.get_timecode()

    @property
    def seconds(self) -> float:
        """Return the timecode in seconds as a float. This is a convenience property for
        compatibility with legacy code that expects a float value. Use `timecode.seconds` for
        the underlying Fraction value."""
        return float(self.timecode.seconds)

    @property
    def frame_num(self) -> int:
        """Deprecated alias for frame_number"""
        warnings.warn(
            "`frame_num` is deprecated; use `frame_number` instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.frame_number

    def get_frames(self) -> int:
        """Return the frame number. This is a convenience method for compatibility with legacy
        code that expects a `get_frames()` method. Use `frame_number` for the underlying value."""
        return self.frame_number

    def get_seconds(self) -> float:
        """Return the timecode in seconds as a float. This is a convenience method for
        compatibility with legacy code that expects a `get_seconds()` method. Use
        `timecode.seconds` for the underlying Fraction value."""
        return float(self.timecode.seconds)

    # TODO(v0.9): Remove the methods below with the `FrameTimecode` shim. In v0.7, positions were
    # `FrameTimecode` objects.

    def _to_frame_timecode(self, action: str) -> "FrameTimecode":
        from scenedetect._frame_timecode import FrameTimecode

        warnings.warn(
            f"{action} is deprecated; use `timecode.seconds` or `frame_number` instead.",
            DeprecationWarning,
            stacklevel=3,
        )
        return FrameTimecode(self, self.frame_rate)

    def __add__(self, other: "int | float | str | Timecode | FrameDuration") -> "FrameTimecode":
        if self.frame_rate is None or not _is_legacy_operand(other):
            return NotImplemented
        return self._to_frame_timecode("Adding a value to a FramePosition") + other

    def __int__(self) -> int:
        _warn_deprecated("int(FramePosition)", "frame_number")
        return self.frame_number

    def __float__(self) -> float:
        _warn_deprecated("float(FramePosition)", "seconds")
        return self.seconds

    @property
    def framerate(self) -> float | None:
        """[DEPRECATED] Use `frame_rate` instead."""
        _warn_deprecated("FramePosition.framerate", "frame_rate")
        return None if self.frame_rate is None else float(self.frame_rate)

    def get_framerate(self) -> float | None:
        """[DEPRECATED] Use `frame_rate` instead."""
        _warn_deprecated("FramePosition.get_framerate()", "frame_rate")
        return None if self.frame_rate is None else float(self.frame_rate)

    def equal_frame_rate(self, other: ty.Any) -> bool:
        """[DEPRECATED] Compare `frame_rate` instead."""
        _warn_deprecated("FramePosition.equal_frame_rate()", "frame_rate")
        return _equal_frame_rate(self.frame_rate, other)

    def equal_framerate(self, other: ty.Any) -> bool:
        """[DEPRECATED] Compare `frame_rate` instead."""
        _warn_deprecated("FramePosition.equal_framerate()", "frame_rate")
        return _equal_frame_rate(self.frame_rate, other)

    # A comparison with a number or a string is deprecated. As in v0.7, an `int` is a frame number
    # in the source, and any other value is a time.

    def __eq__(self, other: object) -> bool:
        if other.__class__ is self.__class__:
            assert isinstance(other, FramePosition)
            return (self.timecode, self.frame_number) == (other.timecode, other.frame_number)
        if self.frame_rate is None or not _is_legacy_operand(other):
            return NotImplemented
        try:
            if isinstance(other, str):
                parse_frame_or_time(other)  # Do not warn if `other` is not a time.
            return self._to_frame_timecode(_COMPARE_POSITION) == other
        except ValueError:
            return False  # `other` is a string that is not a time.

    def __lt__(self, other: "FramePosition | int | float | str | Timecode") -> bool:
        if isinstance(other, FramePosition):
            return self.frame_number < other.frame_number
        if self.frame_rate is None or not _is_legacy_operand(other):
            return NotImplemented
        return self._to_frame_timecode(_COMPARE_POSITION) < other

    def __le__(self, other: "FramePosition | int | float | str | Timecode") -> bool:
        if isinstance(other, FramePosition):
            return self.frame_number <= other.frame_number
        if self.frame_rate is None or not _is_legacy_operand(other):
            return NotImplemented
        return self._to_frame_timecode(_COMPARE_POSITION) <= other

    def __gt__(self, other: "FramePosition | int | float | str | Timecode") -> bool:
        if isinstance(other, FramePosition):
            return self.frame_number > other.frame_number
        if self.frame_rate is None or not _is_legacy_operand(other):
            return NotImplemented
        return self._to_frame_timecode(_COMPARE_POSITION) > other

    def __ge__(self, other: "FramePosition | int | float | str | Timecode") -> bool:
        if isinstance(other, FramePosition):
            return self.frame_number >= other.frame_number
        if self.frame_rate is None or not _is_legacy_operand(other):
            return NotImplemented
        return self._to_frame_timecode(_COMPARE_POSITION) >= other


@dataclass(frozen=True)
class FrameDuration:
    """Represents a duration of time, including its length in frames and seconds."""

    frames: int
    elapsed: Fraction
    frame_rate: Fraction | None = field(default=None, compare=False, repr=False, kw_only=True)
    """Nominal frame rate of the stream, if known. It does not affect comparisons."""

    # Ordering uses the time, which is exact on VFR video. An `int` is a number of frames. Any other
    # value is a time in seconds, as for :data:`TimecodeLike` inputs.

    def _operands(self, other: ty.Any) -> tuple[ty.Any, ty.Any] | None:
        if isinstance(other, FrameDuration):
            return self.elapsed, other.elapsed
        if isinstance(other, Fraction):
            return self.elapsed, other
        if isinstance(other, bool) or not isinstance(other, (int, float, str, Timecode)):
            return None
        if isinstance(other, (int, float)):
            return (self.frames if isinstance(other, int) else float(self.elapsed)), other
        value = parse_frame_or_time(other)
        return (self.frames if isinstance(value, int) else self.elapsed), value

    def __eq__(self, other: object) -> bool:
        if isinstance(other, FrameDuration):
            return (self.frames, self.elapsed) == (other.frames, other.elapsed)
        try:
            operands = self._operands(other)
        except ValueError:
            return False  # `other` is a string that is not a time.
        return NotImplemented if operands is None else operands[0] == operands[1]

    def __lt__(self, other: "FrameDuration | Fraction | int | float | str | Timecode") -> bool:
        operands = self._operands(other)
        return NotImplemented if operands is None else operands[0] < operands[1]

    def __le__(self, other: "FrameDuration | Fraction | int | float | str | Timecode") -> bool:
        operands = self._operands(other)
        return NotImplemented if operands is None else operands[0] <= operands[1]

    def __gt__(self, other: "FrameDuration | Fraction | int | float | str | Timecode") -> bool:
        operands = self._operands(other)
        return NotImplemented if operands is None else operands[0] > operands[1]

    def __ge__(self, other: "FrameDuration | Fraction | int | float | str | Timecode") -> bool:
        operands = self._operands(other)
        return NotImplemented if operands is None else operands[0] >= operands[1]

    @ty.overload
    def __add__(self, other: "FrameDuration") -> "FrameDuration": ...
    @ty.overload
    def __add__(self, other: "FramePosition | int | float | str | Timecode") -> "FrameTimecode": ...
    def __add__(self, other: ty.Any) -> "FrameDuration | FrameTimecode":
        if isinstance(other, FrameDuration):
            return FrameDuration(
                self.frames + other.frames,
                self.elapsed + other.elapsed,
                frame_rate=self.frame_rate or other.frame_rate,
            )
        legacy = isinstance(other, FramePosition) or _is_legacy_operand(other)
        if self.frame_rate is None or not legacy:
            return NotImplemented
        return self._to_frame_timecode("Adding a value to a FrameDuration") + other

    @ty.overload
    def __sub__(self, other: "FrameDuration") -> "FrameDuration": ...
    @ty.overload
    def __sub__(self, other: "FramePosition | int | float | str | Timecode") -> "FrameTimecode": ...
    def __sub__(self, other: ty.Any) -> "FrameDuration | FrameTimecode":
        if isinstance(other, FrameDuration):
            return FrameDuration(
                max(0, self.frames - other.frames),
                max(Fraction(0), self.elapsed - other.elapsed),
                frame_rate=self.frame_rate or other.frame_rate,
            )
        legacy = isinstance(other, FramePosition) or _is_legacy_operand(other)
        if self.frame_rate is None or not legacy:
            return NotImplemented
        return self._to_frame_timecode("Subtracting a value from a FrameDuration") - other

    def get_timecode(
        self, precision: int = 3, use_rounding: bool = True, nearest_frame: bool | None = None
    ) -> str:
        """Format `elapsed` as HH:MM:SS[.nnn]. `nearest_frame` is deprecated and has no effect."""
        if nearest_frame is not None:
            _warn_unused("nearest_frame")
        elapsed = Fraction(self.elapsed)
        timecode = Timecode(pts=elapsed.numerator, time_base=Fraction(1, elapsed.denominator))
        return timecode.get_timecode(precision=precision, use_rounding=use_rounding)

    def __str__(self) -> str:
        return self.get_timecode()

    # TODO(v0.9): Remove the methods below with the `FrameTimecode` shim. In v0.7, the difference
    # between two positions was a `FrameTimecode`.

    def _to_frame_timecode(self, action: str) -> "FrameTimecode":
        from scenedetect._frame_timecode import FrameTimecode

        warnings.warn(
            f"{action} is deprecated; use `elapsed` or `frames` instead.",
            DeprecationWarning,
            stacklevel=3,
        )
        return FrameTimecode(self, self.frame_rate)

    def __int__(self) -> int:
        _warn_deprecated("int(FrameDuration)", "frames")
        return self.frames

    def __float__(self) -> float:
        _warn_deprecated("float(FrameDuration)", "elapsed")
        return float(self.elapsed)

    @property
    def framerate(self) -> float | None:
        """[DEPRECATED] Use `frame_rate` instead."""
        _warn_deprecated("FrameDuration.framerate", "frame_rate")
        return None if self.frame_rate is None else float(self.frame_rate)

    def equal_frame_rate(self, other: ty.Any) -> bool:
        """[DEPRECATED] Compare `frame_rate` instead."""
        _warn_deprecated("FrameDuration.equal_frame_rate()", "frame_rate")
        return _equal_frame_rate(self.frame_rate, other)

    def equal_framerate(self, other: ty.Any) -> bool:
        """[DEPRECATED] Compare `frame_rate` instead."""
        _warn_deprecated("FrameDuration.equal_framerate()", "frame_rate")
        return _equal_frame_rate(self.frame_rate, other)

    def get_framerate(self) -> float | None:
        """[DEPRECATED] Use `frame_rate` instead."""
        _warn_deprecated("FrameDuration.get_framerate()", "frame_rate")
        return None if self.frame_rate is None else float(self.frame_rate)

    @property
    def seconds(self) -> float:
        """[DEPRECATED] Use `elapsed` instead."""
        _warn_deprecated("FrameDuration.seconds", "elapsed")
        return float(self.elapsed)

    @property
    def frame_num(self) -> int:
        """[DEPRECATED] Use `frames` instead."""
        _warn_deprecated("FrameDuration.frame_num", "frames")
        return self.frames

    def get_seconds(self) -> float:
        """[DEPRECATED] Use `elapsed` instead."""
        _warn_deprecated("FrameDuration.get_seconds()", "elapsed")
        return float(self.elapsed)

    def get_frames(self) -> int:
        """[DEPRECATED] Use `frames` instead."""
        _warn_deprecated("FrameDuration.get_frames()", "frames")
        return self.frames


def _equal_frame_rate(frame_rate: Fraction | None, other: ty.Any) -> bool:
    other = getattr(other, "frame_rate", other)
    if frame_rate is None or other is None:
        return False
    return math.fabs(float(frame_rate) - float(other)) < MAX_FPS_DELTA


def _is_legacy_operand(value: ty.Any) -> bool:
    """True for values that v0.7 could add to a position, or subtract from one."""
    types = (int, float, str, Timecode, FrameDuration)
    return isinstance(value, types) and not isinstance(value, bool)


def _warn_unused(argument: str):
    warnings.warn(f"`{argument}` has no effect.", DeprecationWarning, stacklevel=3)


def _warn_deprecated_name(name: str):
    if name == "FrameTimecode":
        new = "`FramePosition` for positions, and a frame number, seconds or a string for inputs"
    else:
        new = "`PositionPair`"
    warnings.warn(f"`{name}` is deprecated; use {new}.", DeprecationWarning, stacklevel=3)


def _warn_deprecated(old: str, new: str):
    warnings.warn(f"`{old}` is deprecated; use `{new}` instead.", DeprecationWarning, stacklevel=3)


if ty.TYPE_CHECKING:
    from scenedetect._frame_timecode import FrameTimecode as FrameTimecode

    TimecodePair = tuple[FrameTimecode, FrameTimecode]
else:

    def __getattr__(name: str) -> ty.Any:
        # TODO(v0.9): Remove with the `FrameTimecode` shim. Type checkers must not see this
        # function, because it hides incorrect names.
        if name not in ("FrameTimecode", "TimecodePair"):
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        from scenedetect._frame_timecode import FrameTimecode

        _warn_deprecated_name(name)
        return FrameTimecode if name == "FrameTimecode" else tuple[FrameTimecode, FrameTimecode]
