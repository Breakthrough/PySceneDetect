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
"""Context of which command-line options and config settings the user provided."""

import logging
import sys
import typing as ty
from fractions import Fraction

import click

import scenedetect  # Required to access __version__
from scenedetect import AVAILABLE_BACKENDS, open_video
from scenedetect._cli.config import (
    CHOICE_MAP,
    ConfigLoadFailure,
    ConfigRegistry,
    CropValue,
    KernelSizeValue,
    ScoreWeightsValue,
)
from scenedetect.backends import VideoStreamAv
from scenedetect.common import (
    MAX_FPS_DELTA,
    FramePosition,
    Timecode,
    TimecodeLike,
    parse_frame_or_time,
)
from scenedetect.detector import SceneDetector
from scenedetect.detectors import (
    AdaptiveDetector,
    ContentDetector,
    HashDetector,
    HistogramDetector,
    ThresholdDetector,
)
from scenedetect.output import is_ffmpeg_available, is_mkvmerge_available
from scenedetect.platform import DEBUG_MODE, init_logger
from scenedetect.scene_manager import SceneManager
from scenedetect.stats_manager import StatsManager
from scenedetect.video_stream import (
    FrameNumbering,
    FrameRateUnavailable,
    VideoOpenFailure,
    VideoStream,
)

logger = logging.getLogger("pyscenedetect")

USER_CONFIG = ConfigRegistry(throw_exception=False)
"""The user config, which can be overriden by command-line. If not found, will be default config."""


class _PipeReader:
    """Read-only view of a pipe. Windows reports pipes as seekable, but seeking on one fails or
    returns bogus positions, so this keeps PyAV from trying."""

    def __init__(self, pipe: ty.BinaryIO):
        self._pipe = pipe

    def read(self, size: int = -1) -> bytes:
        return self._pipe.read(size)

    def seekable(self) -> bool:
        return False


def check_split_video_requirements(use_mkvmerge: bool) -> None:
    """Validates that the proper tool is available on the system to perform the
    `split-video` command.

    Arguments:
        use_mkvmerge: True if mkvmerge (-m), False otherwise.

    Raises: click.BadParameter if the proper video splitting tool cannot be found.
    """

    if (use_mkvmerge and not is_mkvmerge_available()) or not is_ffmpeg_available():
        error_strs = [
            "{EXTERN_TOOL} is required for split-video{EXTRA_ARGS}.".format(
                EXTERN_TOOL="mkvmerge" if use_mkvmerge else "ffmpeg",
                EXTRA_ARGS=" when mkvmerge (-m) is set" if use_mkvmerge else "",
            )
        ]
        error_strs += ["Ensure the program is available on your system and try again."]
        if not use_mkvmerge and is_mkvmerge_available():
            error_strs += ["You can specify mkvmerge (-m) to use mkvmerge for splitting."]
        elif use_mkvmerge and is_ffmpeg_available():
            error_strs += ["You can specify copy (-c) to use ffmpeg stream copying."]
        error_str = "\n".join(error_strs)
        raise click.BadParameter(error_str, param_hint="split-video")


class CliContext:
    """The state of the application representing what video will be processed, how, and what to do
    with the result. This includes handling all input options via command line and config file.
    Once the CLI creates a context, it is executed by passing it to the
    `scenedetect._cli.controller.run_scenedetect` function.
    """

    def __init__(self):
        # State:
        self.config: ConfigRegistry = USER_CONFIG
        self.quiet_mode: bool | None = None
        self.scene_manager: SceneManager | None = None
        self.stats_manager: StatsManager | None = None
        self.save_images: bool = False  # True if the save-images command was specified
        # Result of save-images used by save-html: (image filenames, output directory).
        self.save_images_result: tuple[dict[int, list[str]], str | None] | None = None
        # Preserve the processing start even if short scenes are removed.
        self.start_pos: FramePosition | None = None

        # Input:
        self.video_stream: VideoStream | None = None
        self.use_stdin: bool = False  # --stdin
        self.load_scenes_input: str | None = None  # load-scenes -i/--input
        self.load_scenes_columns: dict[str, str] = {}
        self.start_time: int | Timecode | None = None  # time -s/--start
        self.end_time: int | Timecode | None = None  # time -e/--end
        self.duration: int | Timecode | None = None  # time -d/--duration
        self.frame_skip: int | None = None

        # Options:
        self.drop_short_scenes: bool | None = None
        self.merge_last_scene: bool | None = None
        self.min_scene_len: int | Timecode | None = None
        self.default_detector: tuple[type[SceneDetector], dict[str, ty.Any]] | None = None
        self.output: str | None = None
        self.stats_file_path: str | None = None

        # Output Commands (e.g. split-video, save-images):
        # Commands to run after the detection pipeline. Stored as (callback, args) and invoked with
        # the results of the detection pipeline by the controller.
        self.commands: list[tuple[ty.Callable, dict[str, ty.Any]]] = []

    def add_command(self, command: ty.Callable, command_args: dict[str, ty.Any]):
        """Add `command` to the processing pipeline. Will be called after processing the input."""
        if "output" in command_args and command_args["output"] is None:
            command_args["output"] = self.output
        logger.debug("Adding command: %s(%s)", command.__name__, command_args)
        self.commands.append((command, command_args))

    def add_detector(self, detector: type[SceneDetector], detector_args: dict[str, ty.Any]):
        """Instantiate and add `detector` to the processing pipeline."""
        if self.load_scenes_input:
            raise click.ClickException("The load-scenes command cannot be used with detectors.")
        assert self.scene_manager is not None
        logger.debug("Adding detector: %s(%s)", detector.__name__, detector_args)
        self.scene_manager.add_detector(detector(**detector_args))

    def ensure_detector(self):
        """Ensures at least one detector has been instantiated, otherwise adds a default one."""
        assert self.scene_manager is not None
        assert self.default_detector is not None
        if self.scene_manager.get_num_detectors() == 0:
            logger.debug("No detector specified, adding default detector.")
            (detector_type, detector_args) = self.default_detector
            self.add_detector(detector_type, detector_args)

    def _resolve_min_scene_len(self, command: str, override: str | None) -> int | Timecode:
        """Resolve the minimum scene length for a `detect-*` command, honoring
        the `--drop-short-scenes` flag, command-specific config, and global default."""
        if self.drop_short_scenes:
            return 0
        if override is not None:
            parsed = self.parse_timecode(override)
            assert parsed is not None
            return parsed
        if self.config.is_default(command, "min-scene-len"):
            assert self.min_scene_len is not None
            return self.min_scene_len
        parsed = self.parse_timecode(self.config.get_value(command, "min-scene-len"))
        assert parsed is not None
        return parsed

    @staticmethod
    def _kernel_size_value(kernel_size: int | None) -> KernelSizeValue | None:
        """Validate `--kernel-size` like the config file does, so -1 means auto and bad values
        give a usage error instead of a traceback."""
        if kernel_size is None:
            return None
        try:
            return KernelSizeValue(kernel_size)
        except ValueError as ex:
            raise click.BadParameter(
                "Kernel size must be an odd integer >= 3, or -1 for auto.", param_hint="kernel-size"
            ) from ex

    @staticmethod
    def _weights_value(
        weights: tuple[float, float, float, float] | None,
    ) -> ScoreWeightsValue | None:
        """Validate `--weights` like the config file does, so invalid weights give a usage error
        instead of NaN frame scores."""
        if weights is None:
            return None
        try:
            return ScoreWeightsValue(ContentDetector.Components(*weights))
        except ValueError as ex:
            raise click.BadParameter(str(ex), param_hint="weights") from ex

    def parse_timecode(
        self, value: TimecodeLike | None, correct_pts: bool = False
    ) -> int | Timecode | None:
        """Parse a CLI/config value as integer frames or an exact Timecode.
            None is returned unchanged. With correct_pts, positive frame inputs
            are converted from CLI one-based numbering to zero-based numbering.

        Raises:
            click.BadParameter, click.ClickException
        """
        if value is None:
            return None
        try:
            if self.video_stream is None:
                raise click.ClickException("No input video (-i/--input) was specified.")
            parsed = parse_frame_or_time(value)
            if isinstance(parsed, int):
                if correct_pts and parsed > 0:
                    parsed -= 1
                return parsed
            return Timecode(pts=parsed.numerator, time_base=Fraction(1, parsed.denominator))
        except ValueError as ex:
            raise click.BadParameter(
                "timecode must be in seconds (100.0), frames (100), or HH:MM:SS"
            ) from ex

    def handle_options(
        self,
        input_path: str | None,
        use_stdin: bool,
        output: str | None,
        frame_rate: float | None,
        frame_numbering: str | None,
        stats_file: str | None,
        frame_skip: int | None,
        min_scene_len: str | None,
        drop_short_scenes: bool | None,
        merge_last_scene: bool | None,
        backend: str | None,
        crop: tuple[int, int, int, int] | None,
        downscale: int | None,
        quiet: bool,
        logfile: str | None,
        config: str | None,
        stats: str | None,
        verbosity: str | None,
    ):
        """Parse all global options/arguments passed to the main scenedetect command,
        before other sub-commands (e.g. this function processes the [options] when calling
        `scenedetect [options] [commands [command options]]`).

        Raises:
            click.BadParameter: One of the given options/parameters is invalid.
            click.Abort: Fatal initialization failure.
        """

        # TODO(v1.0): Make the stats value optional (e.g. allow -s only), and allow use of
        # $VIDEO_NAME macro in the name.  Default to $VIDEO_NAME.csv.

        # The `scenedetect` command was just started, let's initialize logging and try to load any
        # config files that were specified.
        init_log: list = []
        try:
            init_failure = not self.config.initialized
            init_log = self.config.get_init_log()
            quiet = not init_failure and quiet
            self._initialize_logging(quiet, verbosity, logfile)

            # Configuration file was specified via CLI argument -c/--config.
            if config and not init_failure:
                self.config = ConfigRegistry(config)
                init_log += self.config.get_init_log()
                # Re-initialize logger with the correct verbosity.
                if verbosity is None and not self.config.is_default("global", "verbosity"):
                    verbosity_str = self.config.get_value("global", "verbosity")
                    assert verbosity_str in CHOICE_MAP["global"]["verbosity"]
                    self.quiet_mode = False
                    self._initialize_logging(verbosity=verbosity_str, logfile=logfile)

        except ConfigLoadFailure as ex:
            init_failure = True
            init_log += ex.init_log
            if ex.reason is not None:
                init_log += [
                    (logging.ERROR, "Error: {}".format(str(ex.reason).replace("\t", "  ")))
                ]
        finally:
            # Make sure we print the version number even on any kind of init failure.
            logger.info("PySceneDetect %s", scenedetect.__version__)
            for log_level, log_str in init_log:
                logger.log(log_level, log_str)
            if init_failure:
                logger.critical("Error processing configuration file.")
                raise SystemExit(1)

        if self.config.config_dict:
            logger.debug("Current configuration:\n%s", str(self.config.config_dict).encode("utf-8"))

        logger.debug("Parsing program options.")
        if stats is not None and frame_skip:
            error_strs = [
                "Unable to detect scenes with stats file if frame skip is not 0.",
                "  Either remove the -fs/--frame-skip option, or the -s/--stats file.\n",
            ]
            logger.error("\n".join(error_strs))
            raise click.BadParameter(
                "Combining the -s/--stats and -fs/--frame-skip options is not supported.",
                param_hint="frame skip + stats file",
            )

        if use_stdin and input_path is not None:
            raise click.BadParameter(
                "-i/--input cannot be used with --stdin.", param_hint="--stdin"
            )

        # Handle case where -i/--input was not specified (e.g. for the `help` command).
        if input_path is None and not use_stdin:
            return

        numbering = FrameNumbering(
            self.config.get_value("global", "frame-numbering", frame_numbering).lower()
        )
        # Open the input video before configuring detection.
        if use_stdin:
            self._open_stdin_stream(frame_rate, backend, frame_numbering=numbering)
        else:
            self._open_video_stream(input_path, frame_rate, backend, frame_numbering=numbering)

        self.output = self.config.get_value("global", "output", output)
        if self.output:
            logger.debug("Output directory set:\n  %s", self.output)

        self.min_scene_len = self.parse_timecode(
            min_scene_len
            if min_scene_len is not None
            else self.config.get_value("global", "min-scene-len"),
        )
        self.drop_short_scenes = self.config.get_value(
            "global", "drop-short-scenes", drop_short_scenes
        )
        self.merge_last_scene = self.config.get_value(
            "global", "merge-last-scene", merge_last_scene
        )
        self.frame_skip = self.config.get_value("global", "frame-skip", frame_skip)

        # Create StatsManager if --stats is specified.
        if stats_file:
            self.stats_file_path = stats_file
            self.stats_manager = StatsManager()

        # Initialize default detector with values in the config file.
        default_detector = self.config.get_value("global", "default-detector")
        if default_detector == "detect-adaptive":
            self.default_detector = (AdaptiveDetector, self.get_detect_adaptive_params())
        elif default_detector == "detect-content":
            self.default_detector = (ContentDetector, self.get_detect_content_params())
        elif default_detector == "detect-hash":
            self.default_detector = (HashDetector, self.get_detect_hash_params())
        elif default_detector == "detect-hist":
            self.default_detector = (HistogramDetector, self.get_detect_hist_params())
        elif default_detector == "detect-threshold":
            self.default_detector = (ThresholdDetector, self.get_detect_threshold_params())
        else:
            raise click.BadParameter("Unknown detector type!", param_hint="default-detector")

        logger.debug("Initializing SceneManager.")
        scene_manager = SceneManager(self.stats_manager)

        downscale_value: int = self.config.get_value("global", "downscale", downscale)
        if downscale_value == 0:
            scene_manager.auto_downscale = True
        else:
            scene_manager.auto_downscale = False
            try:
                scene_manager.downscale = downscale_value
            except ValueError as ex:
                logger.debug(str(ex))
                raise click.BadParameter(str(ex), param_hint="downscale factor") from ex
        scene_manager.interpolation = self.config.get_value("global", "downscale-method")

        # If crop was set, make sure it's valid (e.g. it should cover at least a single pixel).
        try:
            crop = self.config.get_value("global", "crop", CropValue(crop))
            if crop is not None:
                (min_x, min_y) = crop[0:2]
                assert self.video_stream is not None
                frame_size = self.video_stream.frame_size
                if min_x >= frame_size[0] or min_y >= frame_size[1]:
                    region = CropValue(crop)
                    raise ValueError(f"{region} is outside of video boundary of {frame_size}")
                scene_manager.crop = crop
        except ValueError as ex:
            logger.debug(str(ex))
            raise click.BadParameter(str(ex), param_hint="--crop") from ex

        self.scene_manager = scene_manager

    #
    # Detector Parameters
    #

    def get_detect_content_params(
        self,
        threshold: float | None = None,
        luma_only: bool | None = None,
        min_scene_len: str | None = None,
        weights: tuple[float, float, float, float] | None = None,
        kernel_size: int | None = None,
        filter_mode: str | None = None,
    ) -> dict[str, ty.Any]:
        """Get a dict containing user options to construct a ContentDetector with."""
        resolved_min_scene_len = self._resolve_min_scene_len("detect-content", min_scene_len)

        return {
            "weights": self.config.get_value(
                "detect-content", "weights", self._weights_value(weights)
            ),
            "kernel_size": self.config.get_value(
                "detect-content", "kernel-size", self._kernel_size_value(kernel_size)
            ),
            "luma_only": luma_only or self.config.get_value("detect-content", "luma-only"),
            "min_scene_len": resolved_min_scene_len,
            "threshold": self.config.get_value("detect-content", "threshold", threshold),
            "filter_mode": self.config.get_value("detect-content", "filter-mode", filter_mode),
        }

    def get_detect_adaptive_params(
        self,
        threshold: float | None = None,
        min_content_val: float | None = None,
        frame_window: int | None = None,
        luma_only: bool | None = None,
        min_scene_len: str | None = None,
        weights: tuple[float, float, float, float] | None = None,
        kernel_size: int | None = None,
    ) -> dict[str, ty.Any]:
        """Handle detect-adaptive command options and return args to construct one with."""

        resolved_min_scene_len = self._resolve_min_scene_len("detect-adaptive", min_scene_len)

        return {
            "adaptive_threshold": self.config.get_value("detect-adaptive", "threshold", threshold),
            "weights": self.config.get_value(
                "detect-adaptive", "weights", self._weights_value(weights)
            ),
            "kernel_size": self.config.get_value(
                "detect-adaptive", "kernel-size", self._kernel_size_value(kernel_size)
            ),
            "luma_only": luma_only or self.config.get_value("detect-adaptive", "luma-only"),
            "min_content_val": self.config.get_value(
                "detect-adaptive", "min-content-val", min_content_val
            ),
            "min_scene_len": resolved_min_scene_len,
            "window_width": self.config.get_value("detect-adaptive", "frame-window", frame_window),
        }

    def get_detect_threshold_params(
        self,
        threshold: float | None = None,
        fade_bias: float | None = None,
        add_last_scene: bool | None = None,
        min_scene_len: str | None = None,
        min_out_length: str | None = None,
    ) -> dict[str, ty.Any]:
        """Handle detect-threshold command options and return args to construct one with."""

        resolved_min_scene_len = self._resolve_min_scene_len("detect-threshold", min_scene_len)
        # TODO(v1.0): add_last_scene cannot be disabled right now.
        return {
            "add_final_scene": add_last_scene
            or self.config.get_value("detect-threshold", "add-last-scene"),
            # The option and config value are a percent (-100 to 100), the detector wants -1.0 to 1.0.
            # TODO: Add a PercentageValue type to the config module that does this conversion, so
            # other percent options cannot miss it.
            "fade_bias": self.config.get_value("detect-threshold", "fade-bias", fade_bias) / 100.0,
            "min_scene_len": resolved_min_scene_len,
            "min_out_length": self.parse_timecode(
                self.config.get_value("detect-threshold", "min-out-length", min_out_length)
            ),
            "threshold": self.config.get_value("detect-threshold", "threshold", threshold),
        }

    def get_detect_hist_params(
        self,
        threshold: float | None = None,
        bins: int | None = None,
        min_scene_len: str | None = None,
    ) -> dict[str, ty.Any]:
        """Handle detect-hist command options and return args to construct one with."""

        resolved_min_scene_len = self._resolve_min_scene_len("detect-hist", min_scene_len)
        return {
            "bins": self.config.get_value("detect-hist", "bins", bins),
            "min_scene_len": resolved_min_scene_len,
            "threshold": self.config.get_value("detect-hist", "threshold", threshold),
        }

    def get_detect_hash_params(
        self,
        threshold: float | None = None,
        size: int | None = None,
        lowpass: int | None = None,
        min_scene_len: str | None = None,
    ) -> dict[str, ty.Any]:
        """Handle detect-hash command options and return args to construct one with."""

        min_scene_len_frames = self._resolve_min_scene_len("detect-hash", min_scene_len)
        return {
            "lowpass": self.config.get_value("detect-hash", "lowpass", lowpass),
            "min_scene_len": min_scene_len_frames,
            "size": self.config.get_value("detect-hash", "size", size),
            "threshold": self.config.get_value("detect-hash", "threshold", threshold),
        }

    #
    # Private Methods
    #

    def _initialize_logging(
        self,
        quiet: bool | None = None,
        verbosity: str | None = None,
        logfile: str | None = None,
    ):
        """Setup logging based on CLI args and user configuration settings."""
        if quiet is not None:
            self.quiet_mode = bool(quiet)
        curr_verbosity = logging.INFO
        # Convert verbosity into it's log level enum, and override quiet mode if set.
        if verbosity is not None:
            assert verbosity in CHOICE_MAP["global"]["verbosity"]
            if verbosity.lower() == "none":
                self.quiet_mode = True
                verbosity = "info"
            else:
                # Override quiet mode if verbosity is set.
                self.quiet_mode = False
            curr_verbosity = getattr(logging, verbosity.upper())
        else:
            verbosity_str = USER_CONFIG.get_value("global", "verbosity")
            assert verbosity_str in CHOICE_MAP["global"]["verbosity"]
            if verbosity_str.lower() == "none":
                self.quiet_mode = True
            else:
                curr_verbosity = getattr(logging, verbosity_str.upper())
                # Override quiet mode if verbosity is set.
                if not USER_CONFIG.is_default("global", "verbosity"):
                    self.quiet_mode = False
        # Initialize logger with the set CLI args / user configuration.
        init_logger(log_level=curr_verbosity, show_stdout=not self.quiet_mode, log_file=logfile)

    def _open_stdin_stream(
        self,
        frame_rate: float | None,
        backend: str | None,
        frame_numbering: FrameNumbering = FrameNumbering.RELATIVE,
    ):
        if backend not in (None, "pyav") or VideoStreamAv is None:
            raise click.BadParameter(
                "--stdin requires the pyav backend. Install it with `pip install av`.",
                param_hint="--stdin",
            )
        # sys.stdin is None if there is no console, e.g. under pythonw.exe on Windows.
        if sys.stdin is None or sys.stdin.isatty():
            raise click.BadParameter(
                "--stdin requires a video to be piped to the program.", param_hint="--stdin"
            )
        self.use_stdin = True
        self._open_video_stream(None, frame_rate, "pyav", frame_numbering=frame_numbering)

    def _open_video_stream(
        self,
        input_path: str | None,
        frame_rate: float | None,
        backend: str | None,
        frame_numbering: FrameNumbering = FrameNumbering.RELATIVE,
    ):
        input_hint = "--stdin" if self.use_stdin else "-i/--input"
        # The backend may come from the config file or its default (opencv), not just -b/--backend.
        backend = self.config.get_value("global", "backend", backend)
        if input_path is not None and "%" in input_path and backend != "opencv":
            raise click.BadParameter(
                "The OpenCV backend (`--backend opencv`) must be used to process image sequences.",
                param_hint="-i/--input",
            )
        if frame_rate is not None and frame_rate < MAX_FPS_DELTA:
            raise click.BadParameter("Invalid frame rate specified!", param_hint="-f/--frame-rate")
        try:
            if backend not in AVAILABLE_BACKENDS:
                raise click.BadParameter(
                    f"Specified backend {backend} is not available on this system!",
                    param_hint="-b/--backend",
                )

            # Open the video with the specified backend, loading any required config settings.
            if input_path is None:  # --stdin
                self.video_stream = VideoStreamAv(
                    # _PipeReader only implements the part of BinaryIO that PyAV uses.
                    ty.cast(ty.BinaryIO, _PipeReader(sys.stdin.buffer)),
                    frame_rate=frame_rate,
                    frame_numbering=frame_numbering,
                    name="stdin",
                    threading_mode=self.config.get_value("backend-pyav", "threading-mode"),
                    suppress_output=self.config.get_value("backend-pyav", "suppress-output"),
                )
            elif backend == "pyav":
                self.video_stream = open_video(
                    path=input_path,
                    frame_rate=frame_rate,
                    frame_numbering=frame_numbering,
                    backend=backend,
                    threading_mode=self.config.get_value("backend-pyav", "threading-mode"),
                    suppress_output=self.config.get_value("backend-pyav", "suppress-output"),
                )
            elif backend == "opencv":
                self.video_stream = open_video(
                    path=input_path,
                    frame_rate=frame_rate,
                    frame_numbering=frame_numbering,
                    backend=backend,
                    max_decode_attempts=self.config.get_value(
                        "backend-opencv", "max-decode-attempts"
                    ),
                )
            # Handle backends without any config options.
            else:
                self.video_stream = open_video(
                    path=input_path,
                    frame_rate=frame_rate,
                    backend=backend,
                    frame_numbering=frame_numbering,
                )
            if not self.video_stream.name:
                logger.warning(
                    "Could not determine a video name from the input path, so $VIDEO_NAME will be"
                    " empty in output filenames."
                )
            duration_str = "unknown"
            duration = self.video_stream.duration
            if duration is not None:
                duration_str = Timecode(
                    pts=duration.numerator,
                    time_base=Fraction(1, duration.denominator),
                ).get_timecode()
            frame_count = self.video_stream.frame_count
            frame_count_str = str(frame_count) if frame_count is not None else "unknown"

            rate = self.video_stream.frame_rate
            logger.debug(f"""Video information:
  Backend:      {type(self.video_stream).__name__}
  Resolution:   {self.video_stream.frame_size}
  Frame rate:   {float(rate):.3f} ({rate.numerator}/{rate.denominator})
  Duration:     {duration_str}
  Frame count:  {frame_count_str}""")

        except FrameRateUnavailable as ex:
            if DEBUG_MODE:
                raise
            raise click.BadParameter(
                "Failed to obtain frame rate for input video. Manually specify frame rate with the"
                " -f/--frame-rate option, or try re-encoding the file.",
                param_hint=input_hint,
            ) from ex
        except VideoOpenFailure as ex:
            if DEBUG_MODE:
                raise
            raise click.BadParameter(
                "Failed to open input video{}: {}".format(
                    f" using {backend} backend" if backend else "", str(ex)
                ),
                param_hint=input_hint,
            ) from ex
        except OSError as ex:
            if DEBUG_MODE:
                raise
            raise click.BadParameter(f"Input error:\n\n\t{ex!s}\n", param_hint=input_hint) from None
