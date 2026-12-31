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
"""Logic for the PySceneDetect command."""

import csv
import logging
import time
import warnings

from scenedetect._cli.context import CliContext
from scenedetect.backends import VideoStreamCv2, VideoStreamMoviePy
from scenedetect.common import FrameTimecode
from scenedetect.platform import get_and_create_path
from scenedetect.scene_manager import CutList, SceneList, get_scenes_from_cuts
from scenedetect.video_stream import SeekError, VideoStream

logger = logging.getLogger("pyscenedetect")


def run_scenedetect(context: CliContext) -> bool:
    """Perform main CLI application control logic. Run once all command-line options and
    configuration file options have been validated.

    Arguments:
        context: Prevalidated command-line option context to use for processing.

    Returns:
        False if scene detection failed, True otherwise.
    """
    # No input may have been specified depending on the commands/args that were used.
    logger.debug("Running controller.")
    if context.scene_manager is None:
        logger.debug("No input specified.")
        return True

    # Suppress warnings when reading past EOF in MoviePy (#461).
    if VideoStreamMoviePy and isinstance(context.video_stream, VideoStreamMoviePy):
        is_debug = context.config.get_value("global", "verbosity") != "debug"
        if not is_debug:
            warnings.filterwarnings("ignore", module="moviepy")

    if context.load_scenes_input:
        # Skip detection if load-scenes was used.
        logger.info("Skipping detection, loading scenes from: %s", context.load_scenes_input)
        if context.stats_file_path:
            logger.warning("WARNING: -s/--stats will be ignored due to load-scenes.")
        try:
            scenes, cuts = _load_scenes(context)
        except _InvalidSceneFile as ex:
            logger.critical("Failed to load scenes from %s: %s", context.load_scenes_input, ex)
            return False
        scenes = _postprocess_scene_list(context, scenes)
        logger.info("Loaded %d scenes.", len(scenes))
    else:
        # Perform scene detection on input.
        result = _detect(context)
        if result is None:
            return False
        scenes, cuts = result
        scenes = _postprocess_scene_list(context, scenes)
        # Handle -s/--stats option.
        _save_stats(context)
        if context.solid_detector is not None and context.scene_manager.get_num_detectors() == 1:
            logger.info(
                "Solid-color intervals found: %d", len(context.solid_detector.get_intervals())
            )
        elif scenes:
            logger.info(
                "Detected %d scenes, average shot length %.1f seconds.",
                len(scenes),
                sum([(end_time - start_time).seconds for start_time, end_time in scenes])
                / float(len(scenes)),
            )
        else:
            logger.info("No scenes detected.")

    # Handle post-processing commands the user wants to run (see scenedetect._cli.commands).
    for handler, kwargs in context.commands:
        handler(context=context, scenes=scenes, cuts=cuts, **kwargs)
    return True


def _postprocess_scene_list(context: CliContext, scene_list: SceneList) -> SceneList:
    # Handle --merge-last-scene. If set, when the last scene is shorter than --min-scene-len,
    # it will be merged with the previous one.
    if (
        context.merge_last_scene
        and context.min_scene_len is not None
        and context.min_scene_len > 0
        and len(scene_list) > 1
        and (scene_list[-1][1] - scene_list[-1][0]) < context.min_scene_len
    ):
        new_last_scene = (scene_list[-2][0], scene_list[-1][1])
        scene_list = [*scene_list[:-2], new_last_scene]

    # Handle --drop-short-scenes.
    if (
        context.drop_short_scenes
        and context.min_scene_len is not None
        and context.min_scene_len > 0
    ):
        scene_list = [s for s in scene_list if (s[1] - s[0]) >= context.min_scene_len]

    return scene_list


def _detect(context: CliContext) -> tuple[SceneList, CutList] | None:
    # `time.time()` can return the same value for up to 16 ms on Windows, so the duration can be 0.
    perf_start_time = time.perf_counter()
    assert context.scene_manager is not None
    assert context.video_stream is not None
    assert context.frame_skip is not None

    context.ensure_detector()
    if context.start_time is not None:
        logger.debug("Seeking to start time...")
        try:
            context.video_stream.seek(target=context.start_time)
        except SeekError as ex:
            logger.critical(
                "Failed to seek to %s / frame %d: %s",
                context.start_time.get_timecode(),
                context.start_time.frame_num,
                str(ex),
            )
            return None

    num_frames = context.scene_manager.detect_scenes(
        video=context.video_stream,
        duration=context.duration,
        end_time=context.end_time,
        frame_skip=context.frame_skip,
        show_progress=not context.quiet_mode,
    )

    # Handle case where video failure is most likely due to multiple audio tracks (#179).
    if num_frames <= 0 and isinstance(context.video_stream, VideoStreamCv2):
        logger.critical(
            "Failed to read any frames from video file. This could be caused by the video"
            " having multiple audio tracks. If so, try installing the PyAV backend:\n"
            "      pip install av\n"
            "Or remove the audio tracks by running either:\n"
            "      ffmpeg -i input.mp4 -c copy -an output.mp4\n"
            "      mkvmerge -o output.mkv input.mp4\n"
            "For details, see https://scenedetect.com/faq/"
        )
        return None

    if num_frames <= 0 and context.use_stdin:
        logger.critical(
            "Failed to read any frames from stdin. An MP4 needs its index at the start of the file"
            " to be read from a pipe (ffmpeg -movflags +faststart). Otherwise, try remuxing to MKV"
            " or MPEG-TS:\n"
            "      ffmpeg -i input.mp4 -c copy -f matroska -\n"
        )
        return None

    perf_duration = time.perf_counter() - perf_start_time
    logger.info(
        "Processed %d frames in %.1f seconds (average %.2f FPS).",
        num_frames,
        perf_duration,
        float(num_frames) / perf_duration,
    )

    # Get list of detected cuts/scenes from the SceneManager to generate the required output
    # files, based on the given commands (list-scenes, split-video, save-images, etc...).
    cut_list = context.scene_manager.get_cut_list(show_warning=False)
    scene_list = context.scene_manager.get_scene_list(start_in_scene=True)

    return scene_list, cut_list


def _save_stats(context: CliContext) -> None:
    """Handles saving the statsfile if -s/--stats was specified."""
    if not context.stats_file_path:
        return
    assert context.stats_manager is not None
    if context.stats_manager.is_save_required():
        path = get_and_create_path(context.stats_file_path, context.output)
        logger.info("Saving frame metrics to stats file: %s", path)
        with open(path, mode="w") as file:
            context.stats_manager.save_to_csv(csv_file=file)
    else:
        logger.debug("No frame metrics updated, skipping update of the stats file.")


class _InvalidSceneFile(Exception):
    """The `load-scenes` input file is not valid."""


def _read_scene_starts(context: CliContext) -> list[FrameTimecode]:
    """Read the start of each scene from the `load-scenes` input file.

    Raises:
        _InvalidSceneFile: The start column is missing, or a row is not valid.
    """
    assert context.load_scenes_input
    assert context.load_scenes_column_name is not None
    assert context.video_stream is not None
    column = context.load_scenes_column_name
    frame_rate = context.video_stream.frame_rate
    scene_starts = []
    # Some programs, such as Excel, add a byte order mark to UTF-8 files.
    with open(
        context.load_scenes_input, encoding="utf-8-sig", errors="backslashreplace", newline=""
    ) as input_file:
        reader = csv.reader(input_file)
        # Ignore blank rows. These are common in files that were edited by hand.
        rows = (row for row in reader if any(cell.strip() for cell in row))
        # The column names are in the first row, or in the second row if there is a cutting list.
        headers = next(rows, [])
        if column not in headers:
            headers = next(rows, [])
        if column not in headers:
            raise _InvalidSceneFile(f"there is no column with the name `{column}`.")
        column_index = headers.index(column)
        for row in rows:
            value = row[column_index].strip() if column_index < len(row) else ""
            try:
                # Assume other columns are in seconds except frame numbers. Frame numbers start from
                # index 1 in the CLI output so we correct for that.
                timecode = int(value) - 1 if value.isdigit() else value
                scene_starts.append(FrameTimecode(timecode, fps=frame_rate))
            except ValueError as ex:
                raise _InvalidSceneFile(
                    f"line {reader.line_num} has an invalid value for `{column}`: `{value}`."
                ) from ex
    return sorted(scene_starts)


def _find_end_of_video(video: VideoStream) -> FrameTimecode:
    """Read all frames to find the end of a video that has no known duration."""
    logger.info("The video duration is not known, reading the video to find it...")
    while video.read(decode=False) is not False:
        pass
    end_time = video.position + 1 if video.frame_number > 0 else video.base_timecode
    video.reset()
    return end_time


def _load_scenes(context: CliContext) -> tuple[SceneList, CutList]:
    assert context.video_stream is not None

    # `SceneDetector` works on cuts, so we have to skip the first scene and place the first cut
    # point where the next scenes starts.
    try:
        cut_list = _read_scene_starts(context)[1:]
    except csv.Error as ex:
        raise _InvalidSceneFile(str(ex)) from ex

    start_time = context.video_stream.base_timecode
    if context.start_time is not None:
        start_time = context.start_time
        cut_list = [cut for cut in cut_list if cut > context.start_time]

    end_time = context.end_time
    if end_time is None and context.duration is not None:
        end_time = start_time + context.duration
    # The duration is 0 if the file does not contain it, e.g. if ffmpeg wrote the file to a pipe.
    video_duration = context.video_stream.duration
    if video_duration is not None and video_duration > 0:
        end_time = video_duration if end_time is None else min(end_time, video_duration)
    elif end_time is None:
        end_time = _find_end_of_video(context.video_stream)
        if start_time >= end_time:
            raise _InvalidSceneFile("the start time is not before the end of the video.")

    cut_list = [cut for cut in cut_list if cut < end_time]
    scene_list = get_scenes_from_cuts(cut_list=cut_list, start_pos=start_time, end_pos=end_time)

    return (scene_list, cut_list)
