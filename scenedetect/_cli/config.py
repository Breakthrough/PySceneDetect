#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2023 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""Handles loading configuration files from disk and validating each section. Only validation of the
config file schema and data types are performed. Constants/defaults are also defined here where
possible and re-used by the CLI so that there is one source of truth.
"""

import logging
import math
import os
import os.path
import typing as ty
from abc import ABC, abstractmethod
from configparser import ConfigParser
from configparser import Error as ConfigParserError
from enum import Enum

import click
from platformdirs import user_config_dir

from scenedetect.common import FramePosition, parse_frame_or_time
from scenedetect.detector import FlashFilter
from scenedetect.detectors import ContentDetector
from scenedetect.output.video import _DEFAULT_FFMPEG_ARGS
from scenedetect.platform import DEBUG_MODE
from scenedetect.scene_manager import Interpolation
from scenedetect.video_stream import FrameNumbering

PYAV_THREADING_MODES = ["NONE", "SLICE", "FRAME", "AUTO"]

# Config files are read as UTF-8 on all platforms. The `-sig` form also skips a byte order mark at
# the start of the file, if there is one (e.g. from older versions of Windows Notepad).
_CONFIG_FILE_ENCODING = "utf-8-sig"

LogMessage = tuple[int, str]


class OptionParseFailure(Exception):
    """Raised when a value provided in a user config file fails validation."""

    def __init__(self, error):
        super().__init__()
        self.error = error


class ValidatedValue(ABC):
    """Used to represent configuration values that must be validated against constraints."""

    @property
    @abstractmethod
    def value(self) -> ty.Any:
        """Get the value after validation."""
        ...

    @staticmethod
    @abstractmethod
    def from_config(config_value: str, default: "ValidatedValue") -> "ValidatedValue":
        """Validate and get the user-specified configuration option.

        Raises:
            OptionParseFailure: Value from config file did not meet validation constraints.
        """
        ...

    def __repr__(self) -> str:
        return str(self.value)

    def __str__(self) -> str:
        return str(self.value)


class TimecodeValue(ValidatedValue):
    """Validator for timecode values in seconds (100.0), frames (100), or HH:MM:SS.

    Stores value in original representation."""

    def __init__(self, value: int | float | str):
        # Ensure value is a valid timecode.
        parse_frame_or_time(value)
        self._value = value

    @property
    def value(self) -> int | float | str:
        return self._value

    @staticmethod
    def from_config(config_value: str, default: "TimecodeValue") -> "TimecodeValue":
        try:
            return TimecodeValue(config_value)
        except ValueError as ex:
            raise OptionParseFailure(
                "Timecodes must be in seconds (100.0), frames (100), or HH:MM:SS."
            ) from ex


class RangeValue(ValidatedValue):
    """Validator for int/float ranges. `min_val` and `max_val` are inclusive. A `max_val` of None
    means there is no upper bound."""

    def __init__(
        self,
        value: int | float,
        min_val: int | float,
        max_val: int | float | None,
    ):
        if value < min_val or (max_val is not None and value > max_val):
            # min and max are inclusive.
            raise ValueError()
        self._value = value
        self._min_val = min_val
        self._max_val = max_val

    @property
    def value(self) -> int | float:
        return self._value

    @property
    def min_val(self) -> int | float:
        """Minimum value of the range."""
        return self._min_val

    @property
    def max_val(self) -> int | float | None:
        """Maximum value of the range, or None if there is no upper bound."""
        return self._max_val

    @property
    def click_range(self) -> "click.IntRange | click.FloatRange":
        """A `click` parameter type matching this range's bounds and value type."""
        if isinstance(self._value, int):
            return click.IntRange(
                int(self._min_val), None if self._max_val is None else int(self._max_val)
            )
        return click.FloatRange(
            float(self._min_val), None if self._max_val is None else float(self._max_val)
        )

    @staticmethod
    def from_config(config_value: str, default: "RangeValue") -> "RangeValue":
        try:
            return RangeValue(
                value=int(config_value) if isinstance(default.value, int) else float(config_value),
                min_val=default.min_val,
                max_val=default.max_val,
            )
        except ValueError as ex:
            if default.max_val is None:
                value_type = "an integer" if isinstance(default.value, int) else "a number"
                raise OptionParseFailure(
                    f"Value must be {value_type} of at least {default.min_val}."
                ) from ex
            raise OptionParseFailure(
                f"Value must be between {default.min_val} and {default.max_val}."
            ) from ex


class CropValue(ValidatedValue):
    """Validator for crop region defined as X0 Y0 X1 Y1."""

    _IGNORE_CHARS = (",", "/", "(", ")")
    """Characters to ignore."""

    def __init__(self, value: "str | tuple[int, int, int, int] | CropValue | None" = None):
        self._crop: tuple[int, int, int, int] | None = None
        if isinstance(value, CropValue):
            self._crop = value._crop
        elif value is None:
            return
        else:
            crop: tuple[int, ...] = ()
            if isinstance(value, str):
                translation_table = str.maketrans(
                    {char: " " for char in ScoreWeightsValue._IGNORE_CHARS}
                )
                values = value.translate(translation_table).split()
                crop = tuple(int(val) for val in values)
            elif isinstance(value, tuple):
                crop = value
            if not len(crop) == 4:
                raise ValueError("Crop region must be four numbers of the form X0 Y0 X1 Y1!")
            if any(coordinate < 0 for coordinate in crop):
                raise ValueError("Crop coordinates must be >= 0")
            (x0, y0, x1, y1) = crop
            self._crop = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    @property
    def value(self) -> tuple[int, int, int, int] | None:
        return self._crop

    def __str__(self) -> str:
        if self._crop is None:
            return "(none)"
        x0, y0, x1, y1 = self._crop
        return f"[{x0}, {y0}], [{x1}, {y1}]"

    @staticmethod
    def from_config(config_value: str, default: "CropValue") -> "CropValue":
        try:
            return CropValue(config_value)
        except ValueError as ex:
            raise OptionParseFailure(f"{ex}") from ex


class ScoreWeightsValue(ValidatedValue):
    """Validator for score weight values (currently a tuple of four numbers)."""

    _IGNORE_CHARS = (",", "/", "(", ")")
    """Characters to ignore."""

    def __init__(self, value: str | ContentDetector.Components):
        if isinstance(value, ContentDetector.Components):
            self._value = value
        else:
            translation_table = str.maketrans(
                {char: " " for char in ScoreWeightsValue._IGNORE_CHARS}
            )
            values = value.translate(translation_table).split()
            if not len(values) == 4:
                raise ValueError("Score weights must be specified as four numbers!")
            self._value = ContentDetector.Components(*(float(val) for val in values))
        if not all(math.isfinite(weight) and weight >= 0.0 for weight in self._value):
            raise ValueError("Weights must be finite and non-negative.")
        if not any(self._value):
            raise ValueError("At least one weight must be non-zero.")

    @property
    def value(self) -> ContentDetector.Components:
        return self._value

    def __str__(self) -> str:
        # Space-separated, as the `-w/--weights` option takes them.
        return " ".join(str(float(weight)) for weight in self.value)

    @staticmethod
    def from_config(config_value: str, default: "ScoreWeightsValue") -> "ScoreWeightsValue":
        try:
            return ScoreWeightsValue(config_value)
        except ValueError as ex:
            raise OptionParseFailure(
                "Score weights must be specified as four numbers in the form (H,S,L,E),"
                " e.g. (0.9, 0.2, 2.0, 0.5). Weights must be non-negative, with at least one"
                " non-zero."
                " Commas/brackets/slashes are ignored."
            ) from ex


class KernelSizeValue(ValidatedValue):
    """Validator for kernel sizes (odd integer >= 3, or -1 for auto size)."""

    def __init__(self, value: int):
        self._value: int | None
        if value == -1:
            # Kernel size of -1 maps to None internally for auto-sized kernel.
            self._value = None
        elif value < 3:
            # Disallow other negative values, 0 and 1 (detectors require an odd integer >= 3).
            raise ValueError()
        elif value % 2 == 0:
            # Disallow even values.
            raise ValueError()
        else:
            self._value = value

    @property
    def value(self) -> int | None:
        return self._value

    def __str__(self) -> str:
        if self._value is None:
            return "auto"
        return str(self._value)

    @staticmethod
    def from_config(config_value: str, default: "KernelSizeValue") -> "KernelSizeValue":
        try:
            return KernelSizeValue(int(config_value))
        except ValueError as ex:
            raise OptionParseFailure(
                "Value must be an odd integer >= 3, or set to -1 for auto kernel size."
            ) from ex


class EscapedString(ValidatedValue):
    """Strings that can contain escape sequences, e.g. the literal \n."""

    def __init__(self, value: str, length_limit: int = 0):
        self._value = value.encode("utf-8").decode("unicode_escape")
        if length_limit and len(self._value) > length_limit:
            raise OptionParseFailure(f"Value must be no longer than {length_limit} characters.")

    @property
    def value(self) -> str:
        """Get the value after validation."""
        return self._value

    @staticmethod
    def from_config(
        config_value: str, default: "EscapedString", length_limit: int = 0
    ) -> "EscapedString":
        try:
            return EscapedString(config_value, length_limit)
        except (UnicodeDecodeError, UnicodeEncodeError) as ex:
            raise OptionParseFailure(
                "Value must be valid UTF-8 string with escape characters."
            ) from ex


class EscapedChar(EscapedString):
    """Strings that can contain escape sequences but can be a maximum of 1 character in length."""

    def __init__(self, value: str):
        super().__init__(value, length_limit=1)

    @staticmethod
    def from_config(config_value: str, default: "EscapedString") -> "EscapedChar":
        try:
            return EscapedChar(config_value)
        except (UnicodeDecodeError, UnicodeEncodeError) as ex:
            raise OptionParseFailure(
                "Value must be valid UTF-8 string with escape characters."
            ) from ex


class TimecodeFormat(Enum):
    """Format to display timecodes."""

    FRAMES = 0
    """Print timecodes as exact frame number."""
    TIMECODE = 1
    """Print timecodes in format HH:MM:SS.nnn."""
    SECONDS = 2
    """Print timecodes in seconds SSS.sss."""

    def format(self, position: FramePosition) -> str:
        if self == TimecodeFormat.FRAMES:
            return str(position.frame_number)
        if self == TimecodeFormat.TIMECODE:
            return position.timecode.get_timecode()
        if self == TimecodeFormat.SECONDS:
            return f"{float(position.timecode.seconds):.3f}"
        raise RuntimeError("Unhandled format specifier.")


class FcpFormat(Enum):
    """Format to use with the `save-fcp` command."""

    FCPX = 0
    """Final Cut Pro X XML Format"""
    FCP7 = 1
    """Final Cut Pro 7 XML Format"""


# `ConfigValue` covers every concrete type that can appear as a default in
# `CONFIG_MAP` or as a parsed value in `ConfigRegistry._config`. Custom
# validators (`ValidatedValue` subclasses) and `Enum` defaults are included
# because they appear directly in `CONFIG_MAP`.
ConfigValue = bool | int | float | str | None | ValidatedValue | Enum
ConfigDict = dict[str, dict[str, ConfigValue]]


def default_to_str(value: ConfigValue) -> str:
    """A `CONFIG_MAP` default as it is written in a config file or on the command line:
    `yes`/`no` for flags and the lower-case name for enums. Used for `--help` and the
    generated documentation."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Enum):
        return value.name.lower()
    return str(value)


_CONFIG_FILE_NAME: str = "scenedetect.cfg"
_CONFIG_FILE_DIR: str = user_config_dir("PySceneDetect", False)
_PLACEHOLDER = 0  # Placeholder for image quality default, as the value depends on output format

CONFIG_FILE_PATH: str = os.path.join(_CONFIG_FILE_DIR, _CONFIG_FILE_NAME)
DEFAULT_JPG_QUALITY = 95
DEFAULT_WEBP_QUALITY = 100

CONFIG_MAP: ConfigDict = {
    "backend-opencv": {
        "max-decode-attempts": 5,
    },
    "backend-pyav": {
        "suppress-output": False,
        "threading-mode": "auto",
    },
    "detect-adaptive": {
        "frame-window": RangeValue(2, min_val=1, max_val=None),
        "kernel-size": KernelSizeValue(-1),
        "luma-only": False,
        "min-content-val": RangeValue(15.0, min_val=0.0, max_val=255.0),
        "min-scene-len": TimecodeValue(0),
        "threshold": RangeValue(3.0, min_val=0.0, max_val=255.0),
        "weights": ScoreWeightsValue(ContentDetector.DEFAULT_COMPONENT_WEIGHTS),
    },
    "detect-content": {
        "filter-mode": FlashFilter.Mode.MERGE,
        "kernel-size": KernelSizeValue(-1),
        "luma-only": False,
        "min-scene-len": TimecodeValue(0),
        "threshold": RangeValue(27.0, min_val=0.0, max_val=255.0),
        "weights": ScoreWeightsValue(ContentDetector.DEFAULT_COMPONENT_WEIGHTS),
    },
    "detect-hash": {
        "min-scene-len": TimecodeValue(0),
        "lowpass": RangeValue(2, min_val=1, max_val=256),
        "size": RangeValue(8, min_val=1, max_val=256),
        "threshold": RangeValue(0.35, min_val=0.0, max_val=1.0),
    },
    "detect-hist": {
        "min-scene-len": TimecodeValue(0),
        "threshold": RangeValue(0.20, min_val=0.0, max_val=1.0),
        "bins": RangeValue(128, min_val=1, max_val=256),
    },
    "detect-threshold": {
        "add-last-scene": True,
        "fade-bias": RangeValue(0, min_val=-100.0, max_val=100.0),
        "min-out-length": TimecodeValue("0.1s"),
        "min-scene-len": TimecodeValue(0),
        "threshold": RangeValue(12.0, min_val=0.0, max_val=255.0),
    },
    "load-scenes": {
        "start-frame-col-name": "Start Frame",
        "start-time-col-name": "Start Time (seconds)",
        "end-frame-col-name": "End Frame",
        "end-time-col-name": "End Time (seconds)",
    },
    "list-scenes": {
        "cut-format": TimecodeFormat.TIMECODE,
        "col-separator": EscapedChar(","),
        "display-cuts": True,
        "display-scenes": True,
        "filename": "$VIDEO_NAME-Scenes.csv",
        "output": None,
        "row-separator": EscapedString("\n"),
        "no-output-file": False,
        "quiet": False,
        "skip-cuts": False,
    },
    "global": {
        "backend": "opencv",
        "crop": CropValue(),
        "default-detector": "detect-adaptive",
        "downscale": 0,
        "downscale-method": Interpolation.LINEAR,
        "frame-numbering": FrameNumbering.RELATIVE.value,
        "drop-short-scenes": False,
        "frame-skip": 0,
        "merge-last-scene": False,
        "min-scene-len": TimecodeValue("0.6s"),
        "output": None,
        "verbosity": "info",
    },
    "save-chapters": {
        "filename": "$VIDEO_NAME-Chapters.txt",
        "output": None,
        "title": "Scene $SCENE_NUMBER",
    },
    "save-edl": {
        "filename": "$VIDEO_NAME.edl",
        "output": None,
        "reel": "AX",
        "start-timecode": None,
        "title": "$VIDEO_NAME",
    },
    "save-html": {
        "filename": "$VIDEO_NAME-Scenes.html",
        "image-height": 0,
        "image-width": 0,
        "no-images": False,
        "show": False,
    },
    "save-images": {
        "compression": RangeValue(3, min_val=0, max_val=9),
        "filename": "$VIDEO_NAME-Scene-$SCENE_NUMBER-$IMAGE_NUMBER",
        "format": "jpeg",
        "frame-margin": TimecodeValue(1),
        "height": RangeValue(0, min_val=0, max_val=None),
        "interval": TimecodeValue(0),  # Placeholder, as there is no interval by default
        "max-images": RangeValue(0, min_val=0, max_val=None),
        "min-images": RangeValue(1, min_val=1, max_val=None),
        "num-images": RangeValue(3, min_val=1, max_val=None),
        "output": None,
        "quality": RangeValue(_PLACEHOLDER, min_val=0, max_val=100),
        "scale": RangeValue(1.0, min_val=0.0, max_val=None),
        "scale-method": Interpolation.LINEAR,
        "threading": True,
        "width": RangeValue(0, min_val=0, max_val=None),
    },
    "save-otio": {
        "audio": True,
        "filename": "$VIDEO_NAME.otio",
        "name": "$VIDEO_NAME (PySceneDetect)",
        "output": None,
    },
    "save-qp": {
        "disable-shift": False,
        "filename": "$VIDEO_NAME.qp",
        "output": None,
    },
    "save-keyframes": {
        "filename": "$VIDEO_NAME-keyframes.txt",
        "output": None,
    },
    "save-fcp": {
        "format": FcpFormat.FCPX,
        "filename": "$VIDEO_NAME.xml",
        "output": None,
    },
    "split-video": {
        "args": _DEFAULT_FFMPEG_ARGS,
        "copy": False,
        "expand": False,
        "filename": "$VIDEO_NAME-Scene-$SCENE_NUMBER",
        "high-quality": False,
        "mkvmerge": False,
        "output": None,
        "preset": "veryfast",
        "quiet": False,
        "rate-factor": RangeValue(22, min_val=0, max_val=100),
    },
}
"""Mapping of valid configuration file parameters and their default values or placeholders.
The types of these values are used when decoding the configuration file. Valid choices for
certain string options are stored in `CHOICE_MAP`."""

CHOICE_MAP: dict[str, dict[str, list[str]]] = {
    "backend-pyav": {
        "threading-mode": [mode.lower() for mode in PYAV_THREADING_MODES],
    },
    "detect-content": {
        "filter-mode": [mode.name.lower() for mode in FlashFilter.Mode],
    },
    "global": {
        "backend": ["opencv", "pyav", "moviepy"],
        "default-detector": [
            "detect-adaptive",
            "detect-content",
            "detect-threshold",
            "detect-hash",
            "detect-hist",
        ],
        "downscale-method": [value.name.lower() for value in Interpolation],
        "frame-numbering": [mode.value for mode in FrameNumbering],
        "verbosity": ["debug", "info", "warning", "error", "none"],
    },
    "list-scenes": {
        "cut-format": [value.name.lower() for value in TimecodeFormat],
    },
    "save-images": {
        "format": ["jpeg", "png", "webp"],
        "scale-method": [value.name.lower() for value in Interpolation],
    },
    "save-fcp": {
        "format": [value.name.lower() for value in FcpFormat],
    },
    "split-video": {
        "preset": [
            "ultrafast",
            "superfast",
            "veryfast",
            "faster",
            "fast",
            "medium",
            "slow",
            "slower",
            "veryslow",
        ],
    },
}
"""Mapping of string options which can only be of a particular set of values. We use a list instead
of a set to preserve order when generating error contexts. Values are case-insensitive, and must be
in lowercase in this map."""

DEPRECATED_COMMANDS: dict[str, str] = {"export-html": "save-html"}
"""Deprecated config file sections that have a 1:1 mapping to a new replacement."""


def _validate_structure(parser: ConfigParser) -> tuple[bool, list[LogMessage]]:
    """Validates the layout of the section/option mapping. Returns a bool indicating if validation
    was successful, and a list of log messages for the init log."""
    logs: list[LogMessage] = []
    success = True
    all_sections = set(parser.sections())
    for section in all_sections:
        section_name = section
        if section in DEPRECATED_COMMANDS:
            section = DEPRECATED_COMMANDS[section]
            logs.append(
                (
                    logging.WARNING,
                    f"WARNING: [{section_name}] is deprecated and will be removed!"
                    f"Use [{section}] instead.",
                )
            )
            # The parser already handled duplicate sections, but it doesn't know about deprecated
            # aliases. If there's a conflict, make sure we error out instead of warning.
            if section in all_sections:
                success = False
                logs.append(
                    (
                        logging.ERROR,
                        f"[{section_name}] conflicts with [{section}], only specify one.",
                    )
                )
                continue
        elif section not in CONFIG_MAP:
            success = False
            logs.append((logging.ERROR, f"Unsupported config section: [{section_name}]"))
            continue
        for option_name, _ in parser.items(section_name):
            if option_name not in CONFIG_MAP[section]:
                success = False
                logs.append(
                    (
                        logging.ERROR,
                        f"Unsupported config option in [{section_name}]: [{option_name}]",
                    )
                )
    return (success, logs)


def _parse_config(parser: ConfigParser) -> tuple[ConfigDict | None, list[LogMessage]]:
    """Process the given configuration into a key-value mapping. Returns a tuple of the config
    dict itself (or None on failure), and a list of log messages during parsing."""
    (success, logs) = _validate_structure(parser)
    if not success:
        return (None, logs)
    config: ConfigDict = {}
    success = True
    # Re-map deprecated config sections to their replacements. Structure validation above should
    # ensure no conflicts between the two.
    for deprecated_command in DEPRECATED_COMMANDS:
        if deprecated_command in parser:
            replacement = DEPRECATED_COMMANDS[deprecated_command]
            parser[replacement] = parser[deprecated_command]
            del parser[deprecated_command]
    for command in CONFIG_MAP:
        config[command] = {}
        for option in CONFIG_MAP[command]:
            if command in parser and option in parser[command]:
                # Bind to a local so pyright can narrow inside the isinstance branches.
                default_value = CONFIG_MAP[command][option]
                try:
                    value_type = None
                    if isinstance(default_value, bool):
                        value_type = "yes/no value"
                        config[command][option] = parser.getboolean(command, option)
                        continue
                    elif isinstance(default_value, int):
                        value_type = "integer"
                        config[command][option] = parser.getint(command, option)
                        continue
                    elif isinstance(default_value, float):
                        value_type = "number"
                        config[command][option] = parser.getfloat(command, option)
                        continue
                    elif isinstance(default_value, Enum):
                        config_value = (
                            parser.get(command, option).replace("\n", " ").strip().upper()
                        )
                        try:
                            parsed = default_value.__class__[config_value]
                            config[command][option] = parsed
                        except TypeError:
                            success = False
                            logs.append(
                                (
                                    logging.ERROR,
                                    "Invalid value for [{}] option {}': {}. Must be one of: {}.".format(
                                        command,
                                        option,
                                        parser.get(command, option),
                                        ", ".join(
                                            str(choice) for choice in CHOICE_MAP[command][option]
                                        ),
                                    ),
                                )
                            )
                        continue

                except ValueError as _:
                    success = False
                    logs.append(
                        (
                            logging.ERROR,
                            f"Invalid value for [{command}] option '{option}': {parser.get(command, option)} is not a valid {value_type}.",
                        )
                    )
                    continue

                # Handle custom validation types.
                config_value = parser.get(command, option)
                if isinstance(default_value, ValidatedValue):
                    option_type = type(default_value)
                    try:
                        config[command][option] = option_type.from_config(
                            config_value=config_value, default=default_value
                        )
                    except OptionParseFailure as ex:
                        success = False
                        logs.append(
                            (
                                logging.ERROR,
                                f"Invalid value for [{command}] option '{option}':  {config_value}\nError: {ex.error}",
                            )
                        )
                    continue

                # If we didn't process the value as a given type, handle it as a string. We also
                # replace newlines with spaces, and strip any remaining leading/trailing whitespace.
                if value_type is None:
                    config_value = parser.get(command, option).replace("\n", " ").strip()
                    if (
                        command in CHOICE_MAP
                        and option in CHOICE_MAP[command]
                        and config_value.lower() not in CHOICE_MAP[command][option]
                    ):
                        success = False
                        logs.append(
                            (
                                logging.ERROR,
                                "Invalid value for [{}] option '{}': {}. Must be one of: {}.".format(
                                    command,
                                    option,
                                    parser.get(command, option),
                                    ", ".join(choice for choice in CHOICE_MAP[command][option]),
                                ),
                            )
                        )
                        continue
                    config[command][option] = config_value
                    continue

    if not success:
        return (None, logs)
    return (config, logs)


class ConfigLoadFailure(Exception):
    """Raised when a user-specified configuration file fails to be loaded or validated."""

    def __init__(self, init_log: list[LogMessage], reason: Exception | None = None):
        super().__init__()
        self.init_log = init_log
        self.reason = reason


class ConfigRegistry:
    def __init__(self, path: str | None = None, throw_exception: bool = True):
        self._config: ConfigDict = {}  # Options set in the loaded config file.
        self._init_log: list[tuple[int, str]] = []
        self._initialized = False

        try:
            self._load_from_disk(path)
            self._initialized = True

        except ConfigLoadFailure as ex:
            if throw_exception:
                raise
            # If we fail to load the user config file, ensure the object is flagged as
            # uninitialized, and log the error so it can be dealt with if necessary.
            self._init_log = ex.init_log
            if ex.reason is not None:
                self._init_log += [
                    (logging.ERROR, "Error: {}".format(str(ex.reason).replace("\t", "  "))),
                ]
            self._initialized = False

    @property
    def config_dict(self) -> ConfigDict:
        """Current configuration options that are set for each command."""
        return self._config

    @property
    def initialized(self) -> bool:
        """True if the ConfigRegistry was constructed without errors, False otherwise."""
        return self._initialized

    def get_init_log(self):
        """Get initialization log. Consumes the log, so subsequent calls will return None."""
        init_log = self._init_log
        self._init_log = []
        return init_log

    def _log(self, log_level: int, log_str: str) -> None:
        self._init_log.append((log_level, log_str))

    def _load_from_disk(self, path=None):
        # Validate `path`, or if not provided, use CONFIG_FILE_PATH if it exists.
        if path:
            self._log(logging.INFO, f"Loading config from file:\n  {path}")
            if not os.path.exists(path):
                self._log(logging.ERROR, f"File not found: {path}")
                raise ConfigLoadFailure(self._init_log)
        else:
            # Gracefully handle the case where there isn't a user config file.
            if not os.path.exists(CONFIG_FILE_PATH):
                self._log(logging.DEBUG, "User config file not found.")
                return
            path = CONFIG_FILE_PATH
            self._log(logging.INFO, f"Loading user config file:\n  {path}")
        # Try to load and parse the config file at `path`.
        config = ConfigParser()
        try:
            with open(path, encoding=_CONFIG_FILE_ENCODING) as config_file:
                config_file_contents = config_file.read()
            config.read_string(config_file_contents, source=path)
        except (ConfigParserError, OSError, UnicodeDecodeError) as ex:
            if DEBUG_MODE:
                raise
            raise ConfigLoadFailure(self._init_log, reason=ex) from None
        # At this point the config file syntax is correct, but we need to still validate
        # the parsed options (i.e. that the options have valid values).
        (config, logs) = _parse_config(config)
        for verbosity, message in logs:
            self._log(verbosity, message)
        if config is None:
            raise ConfigLoadFailure(self._init_log)
        self._config = config

    def is_default(self, command: str, option: str) -> bool:
        """True if specified config option is unset (i.e. the default), False otherwise."""
        return not (command in self._config and option in self._config[command])

    def get_value(
        self,
        command: str,
        option: str,
        override: ty.Any = None,
    ) -> ty.Any:
        """Get the current setting or default value of the specified command option.

        Returns ``ty.Any`` because each (command, option) pair has a known concrete type at
        the call site, but the union across all options is too wide to be useful as a return
        annotation. Callers should know the expected type for the option they are reading.
        """
        assert command in CONFIG_MAP and option in CONFIG_MAP[command]
        default_value = CONFIG_MAP[command][option]
        if override is not None:
            value = override
        elif command in self._config and option in self._config[command]:
            value = self._config[command][option]
        else:
            value = default_value
        if isinstance(value, ValidatedValue):
            return value.value
        if isinstance(default_value, Enum) and isinstance(override, str):
            return default_value.__class__[override.upper().strip()]
        return value

    def get_help_string(self, command: str, option: str, show_default: bool | None = None) -> str:
        """Get a string to specify for the help text indicating the current command option value,
        if set, or the default.

        Arguments:
            command: A command name or, "global" for global options.
            option: Command-line option to set within `command`.
            show_default: Always show default value. Default is False for flag/bool values,
                True otherwise.
        """
        assert command in CONFIG_MAP and option in CONFIG_MAP[command]
        is_flag = isinstance(CONFIG_MAP[command][option], bool)
        if command in self._config and option in self._config[command]:
            return f" [setting: {default_to_str(self._config[command][option])}]"
        if show_default is False or (
            show_default is None and is_flag and CONFIG_MAP[command][option] is False
        ):
            return ""
        return f" [default: {default_to_str(CONFIG_MAP[command][option])}]"
