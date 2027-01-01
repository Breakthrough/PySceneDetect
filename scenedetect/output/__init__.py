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

"""The ``scenedetect.output`` module contains functions which can be used to generate output
based on the output of scene detection. This includes saving images for each scene, exporting to
CSV/HTML, or splitting the input video into individual shots.
"""

import csv
import functools
import inspect
import io
import json
import logging
import math
import os
import typing as ty
from fractions import Fraction
from pathlib import Path
from string import Template
from xml.dom import minidom
from xml.etree import ElementTree

from scenedetect._thirdparty.simpletable import (
    HTMLPage,
    SimpleTable,
    SimpleTableCell,
    SimpleTableImage,
    SimpleTableRow,
)
from scenedetect.common import (
    CutList,
    FrameTimecode,
    SceneList,
    framerate_to_fraction,
)

# Commonly used classes/functions exported under the `scenedetect.output` namespace for brevity.
from scenedetect.output.image import save_images as save_images
from scenedetect.output.video import (
    PathFormatter as PathFormatter,
)
from scenedetect.output.video import (
    SceneMetadata as SceneMetadata,
)
from scenedetect.output.video import (
    VideoMetadata as VideoMetadata,
)
from scenedetect.output.video import (
    default_formatter as default_formatter,
)
from scenedetect.output.video import (
    is_ffmpeg_available as is_ffmpeg_available,
)
from scenedetect.output.video import (
    is_mkvmerge_available as is_mkvmerge_available,
)
from scenedetect.output.video import (
    split_video_ffmpeg as split_video_ffmpeg,
)
from scenedetect.output.video import (
    split_video_mkvmerge as split_video_mkvmerge,
)
from scenedetect.platform import BytePath, StrPath

logger = logging.getLogger("pyscenedetect")


_F = ty.TypeVar("_F", bound=ty.Callable[..., ty.Any])


@ty.runtime_checkable
class _SupportsWrite(ty.Protocol):
    """Any object with a `write` method accepting text (e.g. an open text file)."""

    def write(self, s: str, /) -> object: ...


def _open_output_file(output_format: str) -> ty.Callable[[_F], _F]:
    """Allows a writer's first argument to be an open text file or a filesystem path.

    File handles remain open after the writer returns. Path-based output is rendered in memory
    before the destination is opened, then written as UTF-8 with no newline translation.
    """

    def decorator(func: _F) -> _F:
        parameters = tuple(inspect.signature(func).parameters.values())
        assert parameters and parameters[0].kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
        parameter_name = parameters[0].name

        @functools.wraps(func)
        def wrapper(*args: ty.Any, **kwargs: ty.Any) -> ty.Any:
            if args:
                output_file = args[0]
            elif parameter_name in kwargs:
                output_file = kwargs[parameter_name]
            else:
                # Let the call itself raise the usual TypeError for the missing argument.
                return func(*args, **kwargs)

            if not isinstance(output_file, (str, bytes, os.PathLike)):
                if not isinstance(output_file, _SupportsWrite):
                    raise TypeError(
                        f"{parameter_name} must be a filesystem path or writable text file"
                    )
                logger.info(
                    "Writing scenes in %s format to %s",
                    output_format,
                    getattr(output_file, "name", "<file-like object>"),
                )
                return func(*args, **kwargs)

            with io.StringIO(newline="") as output_buffer:
                if args:
                    result = func(output_buffer, *args[1:], **kwargs)
                else:
                    kwargs[parameter_name] = output_buffer
                    result = func(**kwargs)
                contents = output_buffer.getvalue()

            logger.info("Writing scenes in %s format to %s", output_format, output_file)
            with open(output_file, "w", encoding="utf-8", newline="") as file_handle:
                file_handle.write(contents)

            return result

        return ty.cast(_F, wrapper)

    return decorator


@_open_output_file("CSV")
def write_scene_list(
    output_csv_file: StrPath | BytePath | ty.TextIO,
    scene_list: SceneList,
    include_cut_list: bool = True,
    cut_list: CutList | None = None,
    col_separator: str = ",",
    row_separator: str = "\n",
):
    """Writes the given list of scenes to an output file handle in CSV format.

    Arguments:
        output_csv_file: Handle to open file in write mode, or a filesystem path. A path is
            opened with a context manager so the file is closed after writing.
        scene_list: List of pairs of FrameTimecodes denoting each scene's start/end FrameTimecode.
        include_cut_list: Bool indicating if the first row should include the timecodes where
            each scene starts. Should be set to False if RFC 4180 compliant CSV output is required.
        cut_list: Optional list of FrameTimecode objects denoting the cut list (i.e. the frames
            in the video that need to be split to generate individual scenes). If not specified,
            the cut list is generated using the start times of each scene following the first one.
        col_separator: Delimiter to use between values. Must be single character.
        row_separator: Line terminator to use between rows.

    Raises:
        TypeError: "delimiter" must be a 1-character string
    """
    # `_open_output_file` replaces filesystem paths with writable text streams.
    assert isinstance(output_csv_file, _SupportsWrite)
    output_file = output_csv_file
    csv_writer = csv.writer(output_file, delimiter=col_separator, lineterminator=row_separator)
    # If required, output the cutting list as the first row (i.e. before the header row).
    if include_cut_list:
        csv_writer.writerow(
            [
                "Timecode List:",
                *(cut_list if cut_list else [start.get_timecode() for start, _ in scene_list[1:]]),
            ]
        )
    csv_writer.writerow(
        [
            "Scene Number",
            "Start Frame",
            "Start Timecode",
            "Start Time (seconds)",
            "End Frame",
            "End Timecode",
            "End Time (seconds)",
            "Length (frames)",
            "Length (timecode)",
            "Length (seconds)",
        ]
    )
    for i, (start, end) in enumerate(scene_list):
        duration = end - start
        csv_writer.writerow(
            [
                f"{i + 1:d}",
                f"{start.frame_num + 1:d}",
                start.get_timecode(),
                f"{start.seconds:.3f}",
                f"{end.frame_num:d}",
                end.get_timecode(),
                f"{end.seconds:.3f}",
                f"{duration.frame_num:d}",
                duration.get_timecode(),
                f"{duration.seconds:.3f}",
            ]
        )


def write_scene_list_html(
    output_html_filename: str,
    scene_list: SceneList,
    cut_list: CutList | None = None,
    css: str | None = None,
    css_class: str = "mytable",
    image_filenames: dict[int, list[str]] | None = None,
    image_width: int | None = None,
    image_height: int | None = None,
):
    """Writes the given list of scenes to an output file handle in html format.

    Arguments:
        output_html_filename: filename of output html file
        scene_list: List of pairs of FrameTimecodes denoting each scene's start/end FrameTimecode.
        cut_list: Optional list of FrameTimecode objects denoting the cut list (i.e. the frames
            in the video that need to be split to generate individual scenes). If not passed,
            the start times of each scene (besides the 0th scene) is used instead.
        css: String containing all the css information for the resulting html page.
        css_class: String containing the named css class
        image_filenames: dict where key i contains a list of the filenames of the images
            saved from that scene (the number of images can differ between scenes)
        image_width: Optional desired width of images in table in pixels
        image_height: Optional desired height of images in table in pixels
    """
    logger.info("Exporting scenes to html:\n %s:", output_html_filename)
    if not css:
        css = """
        table.mytable {
            font-family: times;
            font-size:12px;
            color:#000000;
            border-width: 1px;
            border-color: #eeeeee;
            border-collapse: collapse;
            background-color: #ffffff;
            width=100%;
            max-width:550px;
            table-layout:fixed;
        }
        table.mytable th {
            border-width: 1px;
            padding: 8px;
            border-style: solid;
            border-color: #eeeeee;
            background-color: #e6eed6;
            color:#000000;
        }
        table.mytable td {
            border-width: 1px;
            padding: 8px;
            border-style: solid;
            border-color: #eeeeee;
        }
        #code {
            display:inline;
            font-family: courier;
            color: #3d9400;
        }
        #string {
            display:inline;
            font-weight: bold;
        }
        """

    # Output Timecode list
    timecode_table = SimpleTable(
        [
            ["Timecode List:"]
            + (cut_list if cut_list else [start.get_timecode() for start, _ in scene_list[1:]])
        ],
        css_class=css_class,
    )

    # Output list of scenes
    header_row = [
        "Scene Number",
        "Start Frame",
        "Start Timecode",
        "Start Time (seconds)",
        "End Frame",
        "End Timecode",
        "End Time (seconds)",
        "Length (frames)",
        "Length (timecode)",
        "Length (seconds)",
    ]
    scene_rows = []
    for i, (start, end) in enumerate(scene_list):
        duration = end - start

        row = SimpleTableRow(
            [
                f"{i + 1:d}",
                f"{start.frame_num + 1:d}",
                start.get_timecode(),
                f"{start.seconds:.3f}",
                f"{end.frame_num:d}",
                end.get_timecode(),
                f"{end.seconds:.3f}",
                f"{duration.frame_num:d}",
                duration.get_timecode(),
                f"{duration.seconds:.3f}",
            ]
        )

        if image_filenames:
            for image in image_filenames[i]:
                row.add_cell(
                    SimpleTableCell(SimpleTableImage(image, width=image_width, height=image_height))
                )

        scene_rows.append(row)

    # The table is built after the loop so it is still written when there are no scenes.
    scene_table = SimpleTable(rows=scene_rows, header_row=header_row, css_class=css_class)

    # Write html file
    page = HTMLPage()
    page.add_table(timecode_table)
    page.add_table(scene_table)
    page.css = css
    page.save(output_html_filename)


def _edl_nominal_rate(frame_rate: Fraction | float) -> int | None:
    """Frames per timecode second when counting `frame_rate` as non-drop-frame timecode.

    Returns the whole number of frames per second for whole-number rates and for NTSC-style
    ``N * 1000/1001`` rates (24 for 23.976, 30 for 29.97, 60 for 59.94). Returns ``None`` for any
    other rate (e.g. the average rate of a VFR source, or 12.5 fps), for which non-drop-frame
    timecode is not defined.
    """
    # `framerate_to_fraction` snaps near-NTSC and whole-number floats to their canonical form.
    canonical = framerate_to_fraction(float(frame_rate))
    if canonical.denominator == 1:
        return canonical.numerator
    if canonical.denominator == 1001 and canonical.numerator % 1000 == 0:
        return canonical.numerator // 1000
    return None


def _edl_second_start_frame(second: int, frame_rate: Fraction | float) -> int:
    """First frame of timecode second `second` at a rate with no nominal rate."""
    return round(second * float(frame_rate))


def _edl_timecode(timecode: FrameTimecode) -> str:
    """Format `timecode` as non-drop-frame ``HH:MM:SS:FF`` for a CMX 3600 EDL entry.

    Non-drop-frame timecode counts frames at the nominal rate: a timecode second is 24 frames at
    23.976 fps and 30 frames at 29.97 fps, so the timecode runs slightly behind wall-clock time
    (about 3.6 seconds per hour). Rates that are neither whole numbers nor ``N * 1000/1001`` have
    no nominal rate; for those, ``HH:MM:SS`` follows wall-clock seconds and ``FF`` counts frames
    from the first frame of that second, matching :func:`_parse_edl_start_timecode`.

    Timecode is 24-hour, so an event that runs past midnight wraps back to ``00:00:00:00``.
    """
    frame_rate = timecode.frame_rate
    assert frame_rate is not None
    frames = timecode.frame_num
    nominal_rate = _edl_nominal_rate(frame_rate)
    if nominal_rate is not None:
        frames_part = frames % nominal_rate
        total_seconds = frames // nominal_rate
    else:
        # Largest second whose first frame is at or before `frames`. The next second's first frame
        # can round down onto `frames`, so step past `frames // frame_rate` when it does.
        total_seconds = int(frames // frame_rate)
        while _edl_second_start_frame(total_seconds + 1, frame_rate) <= frames:
            total_seconds += 1
        frames_part = frames - _edl_second_start_frame(total_seconds, frame_rate)
    hours, minutes, seconds = (
        # SMPTE timecode is 24-hour: an event that runs past midnight wraps back to 00:00:00:00.
        (total_seconds // 3600) % 24,
        (total_seconds // 60) % 60,
        total_seconds % 60,
    )
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{frames_part:02d}"


def _parse_edl_start_timecode(value: str, frame_rate: Fraction | float) -> int:
    """Parse a SMPTE ``HH:MM:SS:FF`` (or 8-digit ``HHMMSSFF``) start timecode into a frame count.

    The timecode is read as non-drop-frame, counting frames at the nominal rate when
    `frame_rate` has one (see :func:`_edl_nominal_rate`), so it round-trips through
    :func:`_edl_timecode`.
    """
    stripped = value.strip()
    if ":" in stripped:
        parts = stripped.split(":")
    elif stripped.isdigit() and len(stripped) == 8:
        parts = [stripped[0:2], stripped[2:4], stripped[4:6], stripped[6:8]]
    else:
        raise ValueError(
            f"Invalid start timecode {value!r}: expected HH:MM:SS:FF or 8 digits (HHMMSSFF)."
        )
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        raise ValueError(
            f"Invalid start timecode {value!r}: expected HH:MM:SS:FF or 8 digits (HHMMSSFF)."
        )
    hours, minutes, seconds, frames = (int(p) for p in parts)
    nominal_rate = _edl_nominal_rate(frame_rate)
    max_frames = nominal_rate if nominal_rate is not None else math.ceil(float(frame_rate))
    if hours >= 24 or minutes >= 60 or seconds >= 60 or frames >= max_frames:
        raise ValueError(
            f"Invalid start timecode {value!r}: HH<24, MM<60, SS<60, FF<{max_frames} required."
        )
    total_seconds = hours * 3600 + minutes * 60 + seconds
    if nominal_rate is not None:
        return total_seconds * nominal_rate + frames
    return _edl_second_start_frame(total_seconds, frame_rate) + frames


@_open_output_file("EDL")
def write_scene_list_edl(
    output_path: StrPath | BytePath | ty.TextIO,
    scene_list: SceneList,
    title: str = "PySceneDetect",
    reel: str = "AX",
    start_timecode: str | None = None,
):
    """Writes the given list of scenes to `output_path` in CMX 3600 EDL format.

    Arguments:
        output_path: Open text file or path to write the EDL file to. Parent directories must
            exist. When a path is provided, the file is closed after writing.
        scene_list: List of scenes as pairs of FrameTimecodes denoting each scene's start/end.
        title: Title header written as ``TITLE:`` in the EDL.
        reel: Reel name used for each event. Typically 2-8 uppercase characters.
        start_timecode: Optional SMPTE timecode (``HH:MM:SS:FF`` or 8-digit ``HHMMSSFF``) added to
            every event so the EDL aligns with the source media's on-screen timecode. Applied to
            both source and record columns.

    Timecodes are written as non-drop-frame (``FCM: NON-DROP FRAME``), counting frames at the
    nominal rate: 24 per timecode second at 23.976 fps, 30 at 29.97 fps, and so on. Rates with no
    nominal rate (e.g. the average rate of a VFR source) follow wall-clock seconds.
    """
    # `_open_output_file` replaces filesystem paths with writable text streams.
    assert isinstance(output_path, _SupportsWrite)
    output_file = output_path
    offset_frames = 0
    if start_timecode is not None and start_timecode.strip() and scene_list:
        frame_rate = scene_list[0][0].frame_rate
        assert frame_rate is not None
        offset_frames = _parse_edl_start_timecode(start_timecode, frame_rate)
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for i, (start, end) in enumerate(scene_list):
        in_tc = _edl_timecode(start + offset_frames)
        out_tc = _edl_timecode(end + offset_frames)
        lines.append(f"{(i + 1):03d}  {reel} V     C        {in_tc} {out_tc} {in_tc} {out_tc}")
    # `scenedetect` is imported lazily to avoid a circular import at module load.
    import scenedetect

    output_file.write(f"* CREATED WITH PYSCENEDETECT {scenedetect.__version__}\n")
    output_file.write("\n".join(lines))
    output_file.write("\n")


def _rational_seconds(value: Fraction) -> str:
    """Format a `Fraction` as an FCPXML rational time string.

    FCPXML expresses time as ``<num>/<denom>s`` (or ``<int>s`` for whole seconds). See
    https://developer.apple.com/documentation/professional-video-applications/fcpxml-reference
    """
    if value.denominator == 1:
        return f"{value.numerator}s"
    return f"{value.numerator}/{value.denominator}s"


def _frame_timecode_seconds(tc: FrameTimecode) -> Fraction:
    """Exact seconds for `tc` as a `Fraction`, derived from PTS * time base."""
    return Fraction(tc.pts) * tc.time_base


def _escape_ffmetadata(value: str) -> str:
    """Escape `value` for use in an FFmetadata file.

    The characters ``=``, ``;``, ``#``, ``\\`` and line breaks have special meaning in FFmetadata
    and must be preceded by a backslash. See https://ffmpeg.org/ffmpeg-formats.html#Metadata-2

    If the escaped value ends in a backslash, a space is appended so the backslash can't be read
    together with the line break that follows it.
    """
    for char in ("\\", "=", ";", "#", "\n", "\r"):
        value = value.replace(char, "\\" + char)
    if value.endswith("\\"):
        value += " "
    return value


@_open_output_file("FFMETADATA")
def write_scene_list_ffmetadata(
    output_path: StrPath | BytePath | ty.TextIO,
    scene_list: SceneList,
    title_format_template: str = "Scene $SCENE_NUMBER",
    video_name: str | None = None,
):
    """Writes the given list of scenes to `output_path` as chapters in FFmetadata format.

    The resulting file can be added to a video as chapter markers with ffmpeg, for example:
    ``ffmpeg -i video.mp4 -i chapters.txt -map_chapters 1 -codec copy output.mp4``

    Arguments:
        output_path: Open text file or path to write the FFmetadata file to. Parent directories
            must exist. When a path is provided, the file is closed after writing.
        scene_list: List of scenes as pairs of FrameTimecodes denoting each scene's start/end.
        title_format_template: Template for each chapter's title. ``$SCENE_NUMBER`` is replaced
            with the 1-based scene number, and ``$VIDEO_NAME`` with `video_name` if provided.
        video_name: Name of the video to substitute for ``$VIDEO_NAME`` in the chapter titles. If
            not provided, ``$VIDEO_NAME`` is left as-is.
    """
    # `_open_output_file` replaces filesystem paths with writable text streams.
    assert isinstance(output_path, _SupportsWrite)
    output_file = output_path
    title_template = Template(title_format_template)
    # All placeholders are substituted in a single pass, so a video name containing
    # "$SCENE_NUMBER" or an escaped "$$" in the template is never substituted twice.
    substitutions: dict[str, ty.Any] = {}
    if video_name is not None:
        substitutions["VIDEO_NAME"] = video_name
    lines = [";FFMETADATA1"]
    for i, (start, end) in enumerate(scene_list):
        # Chapter times are written in milliseconds from exact (PTS-based) seconds, so they don't
        # drift on fractional frame rates like 23.976 or 29.97. Rounding up ensures a chapter never
        # starts before the first frame of its scene (e.g. 500.5 ms is written as 501).
        start_ms = math.ceil(_frame_timecode_seconds(start) * 1000)
        end_ms = math.ceil(_frame_timecode_seconds(end) * 1000)
        title = title_template.safe_substitute(substitutions, SCENE_NUMBER=i + 1)
        lines += [
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={start_ms}",
            f"END={end_ms}",
            f"title={_escape_ffmetadata(title)}",
        ]
    output_file.write("\n".join(lines))
    output_file.write("\n")


@_open_output_file("FCPX")
def write_scene_list_fcpx(
    output_path: StrPath | BytePath | ty.TextIO,
    scene_list: SceneList,
    video_path: str | Path,
    frame_rate: Fraction | float,
    frame_size: tuple[int, int],
    video_name: str | None = None,
    source_duration: FrameTimecode | None = None,
):
    """Writes the given list of scenes to `output_path` in Final Cut Pro X XML format (FCPXML 1.9).

    The output follows Apple's FCPXML schema with rational-second time values and a custom
    ``<format>`` derived from the source video's frame rate and resolution. See
    https://developer.apple.com/documentation/professional-video-applications/fcpxml-reference

    Arguments:
        output_path: Open text file or path to write the FCPXML file to. Parent directories must
            exist. When a path is provided, the file is closed after writing.
        scene_list: List of scenes as pairs of FrameTimecodes. Must not be empty.
        video_path: Path to the source video file; written into the output as a ``file://`` URI.
        frame_rate: Source frame rate as a rational `Fraction` (e.g. ``Fraction(24000, 1001)``).
            A float is snapped to its canonical rational rate, as in the other writers.
        frame_size: Source resolution as a ``(width, height)`` tuple in pixels.
        video_name: Display name used for the asset, project, and event. Defaults to the stem
            of `video_path`.
        source_duration: Total duration of the source media, written to ``<asset duration>`` so
            NLEs can resolve clip ranges up to the end of the file. If None or shorter than the
            last scene's end time, falls back to the last scene's end time.
    """
    assert scene_list
    # `_open_output_file` replaces filesystem paths with writable text streams.
    assert isinstance(output_path, _SupportsWrite)
    output_file = output_path
    video_path = Path(video_path)
    if video_name is None:
        video_name = video_path.stem

    ASSET_ID = "r2"
    FORMAT_ID = "r1"

    # A float rate carries no exact numerator/denominator, so snap it to the canonical form
    # first, as `write_scene_list_fcp7` does.
    frame_rate = framerate_to_fraction(float(frame_rate))
    width, height = frame_size
    frame_duration = _rational_seconds(Fraction(frame_rate.denominator, frame_rate.numerator))
    src_uri = video_path.absolute().as_uri()
    asset_end = _frame_timecode_seconds(scene_list[-1][1])
    if source_duration is not None:
        # The duration can be zero or too short if the video metadata is missing or wrong.
        asset_end = max(asset_end, _frame_timecode_seconds(source_duration))
    asset_duration = _rational_seconds(asset_end)
    clip_durations = [_frame_timecode_seconds(end - start) for start, end in scene_list]
    sequence_duration = _rational_seconds(sum(clip_durations, Fraction(0)))

    root = ElementTree.Element("fcpxml", version="1.9")
    resources = ElementTree.SubElement(root, "resources")
    # `name` is cosmetic: Apple publishes no authoritative FFVideoFormat* list, and editors key
    # off frameDuration/width/height. We emit a generated name for display only.
    format_name = f"FFVideoFormat{height}p{round(float(frame_rate) * 100):04d}"
    ElementTree.SubElement(
        resources,
        "format",
        id=FORMAT_ID,
        name=format_name,
        frameDuration=frame_duration,
        width=str(width),
        height=str(height),
    )
    asset = ElementTree.SubElement(
        resources,
        "asset",
        id=ASSET_ID,
        name=video_name,
        start="0s",
        duration=asset_duration,
        hasVideo="1",
        format=FORMAT_ID,
    )
    ElementTree.SubElement(asset, "media-rep", kind="original-media", src=src_uri)

    library = ElementTree.SubElement(root, "library")
    event = ElementTree.SubElement(library, "event", name=video_name)
    project = ElementTree.SubElement(event, "project", name=video_name)
    sequence = ElementTree.SubElement(
        project,
        "sequence",
        format=FORMAT_ID,
        duration=sequence_duration,
        tcStart="0s",
        tcFormat="NDF",
    )
    spine = ElementTree.SubElement(sequence, "spine")

    timeline_offset = Fraction(0)
    for i, ((start, _end), clip_duration) in enumerate(
        zip(scene_list, clip_durations, strict=True)
    ):
        ElementTree.SubElement(
            spine,
            "asset-clip",
            name=f"Shot {i + 1}",
            ref=ASSET_ID,
            offset=_rational_seconds(timeline_offset),
            start=_rational_seconds(_frame_timecode_seconds(start)),
            duration=_rational_seconds(clip_duration),
        )
        timeline_offset += clip_duration

    pretty_xml = minidom.parseString(ElementTree.tostring(root, encoding="unicode")).toprettyxml(
        indent="  "
    )
    output_file.write(pretty_xml)


def _fcp7_declared_rate(frame_rate: Fraction) -> tuple[int, str, Fraction]:
    """Round `frame_rate` to the rate declared by xmeml ``<rate>`` elements.

    xmeml can only express a frame rate as an integer ``<timebase>`` with an ``<ntsc>`` flag
    (which multiplies it by 1000/1001). Only NTSC-style ``N * 1000/1001`` rates set ``ntsc``;
    any other rate, such as the average rate of a VFR source, is rounded to a whole-number
    ``<timebase>``. Returns the ``<timebase>``, the ``<ntsc>`` text (``"True"`` or ``"False"``),
    and the exact declared rate in frames/sec.
    """
    canonical = framerate_to_fraction(float(frame_rate))
    if canonical.denominator == 1001 and canonical.numerator % 1000 == 0:
        return canonical.numerator // 1000, "True", canonical
    timebase = max(1, round(float(frame_rate)))
    return timebase, "False", Fraction(timebase, 1)


@_open_output_file("FCP")
def write_scene_list_fcp7(
    output_path: StrPath | BytePath | ty.TextIO,
    scene_list: SceneList,
    video_path: str | Path,
    frame_rate: Fraction,
    frame_size: tuple[int, int],
    video_name: str | None = None,
    source_duration: FrameTimecode | None = None,
):
    """Writes the given list of scenes to `output_path` in Final Cut Pro 7 XML (xmeml) format.

    See the xmeml element reference at
    https://developer.apple.com/library/archive/documentation/AppleApplications/Reference/FinalCutPro_XML/.
    ``pathurl`` is written as a valid ``file://`` URI per the xmeml spec.

    Arguments:
        output_path: Open text file or path to write the xmeml file to. Parent directories must
            exist. When a path is provided, the file is closed after writing.
        scene_list: List of scenes as pairs of FrameTimecodes. Must not be empty.
        video_path: Path to the source video file; written into the output as a ``file://`` URI.
        frame_rate: Source frame rate as a rational `Fraction`.
        frame_size: Source resolution as a ``(width, height)`` tuple in pixels.
        video_name: Display name used for project and sequence. Defaults to the stem of
            `video_path`.
        source_duration: Total duration of the source media. Required on ``<file>`` so NLEs
            (DaVinci Resolve, Premiere) can seek into the source - without it the clip plays
            frozen. If None or shorter than the last scene's end time, falls back to the last
            scene's end time.
    """
    assert scene_list
    # `_open_output_file` replaces filesystem paths with writable text streams.
    assert isinstance(output_path, _SupportsWrite)
    output_file = output_path
    video_path = Path(video_path)
    if video_name is None:
        video_name = video_path.stem

    root = ElementTree.Element("xmeml", version="5")
    project = ElementTree.SubElement(root, "project")
    ElementTree.SubElement(project, "name").text = video_name
    # Premiere Pro requires `<sequence>` to be inside `<children>` at the project level; a
    # sequence directly under `<project>` fails to import with an empty error.
    project_children = ElementTree.SubElement(project, "children")
    sequence = ElementTree.SubElement(project_children, "sequence")
    ElementTree.SubElement(sequence, "name").text = video_name

    timebase, ntsc, declared_rate = _fcp7_declared_rate(frame_rate)
    declared_fps = float(declared_rate)
    # Round each source position only once. Timeline positions are differences of these values, so
    # each clip has the same length on the timeline and in the source.
    first_in = round(scene_list[0][0].seconds * declared_fps)
    last_out = round(scene_list[-1][1].seconds * declared_fps)
    ElementTree.SubElement(sequence, "duration").text = str(last_out - first_in)

    rate = ElementTree.SubElement(sequence, "rate")
    ElementTree.SubElement(rate, "timebase").text = str(timebase)
    ElementTree.SubElement(rate, "ntsc").text = ntsc

    timecode = ElementTree.SubElement(sequence, "timecode")
    tc_rate = ElementTree.SubElement(timecode, "rate")
    ElementTree.SubElement(tc_rate, "timebase").text = str(timebase)
    ElementTree.SubElement(tc_rate, "ntsc").text = ntsc
    ElementTree.SubElement(timecode, "frame").text = "0"
    ElementTree.SubElement(timecode, "displayformat").text = "NDF"

    width, height = frame_size
    media = ElementTree.SubElement(sequence, "media")
    video = ElementTree.SubElement(media, "video")
    format = ElementTree.SubElement(video, "format")
    sample_chars = ElementTree.SubElement(format, "samplecharacteristics")
    ElementTree.SubElement(sample_chars, "width").text = str(width)
    ElementTree.SubElement(sample_chars, "height").text = str(height)
    track = ElementTree.SubElement(video, "track")

    path_uri = video_path.absolute().as_uri()
    file_duration = last_out
    if source_duration is not None:
        # The duration can be zero or too short if the video metadata is missing or wrong.
        file_duration = max(file_duration, round(source_duration.seconds * declared_fps))
    source_duration_frames = str(file_duration)
    FILE_ID = "file1"

    for i, (start, end) in enumerate(scene_list):
        clip = ElementTree.SubElement(track, "clipitem")
        ElementTree.SubElement(clip, "name").text = f"Shot {i + 1}"
        ElementTree.SubElement(clip, "enabled").text = "TRUE"
        ElementTree.SubElement(clip, "duration").text = source_duration_frames
        clip_rate = ElementTree.SubElement(clip, "rate")
        ElementTree.SubElement(clip_rate, "timebase").text = str(timebase)
        ElementTree.SubElement(clip_rate, "ntsc").text = ntsc
        # Timeline positions are relative to the first scene, so a scene list that does not
        # begin at frame 0 still starts at the beginning of the sequence. Source in/out points
        # remain relative to the start of the source media.
        clip_in = round(start.seconds * declared_fps)
        clip_out = round(end.seconds * declared_fps)
        ElementTree.SubElement(clip, "start").text = str(clip_in - first_in)
        ElementTree.SubElement(clip, "end").text = str(clip_out - first_in)
        ElementTree.SubElement(clip, "in").text = str(clip_in)
        ElementTree.SubElement(clip, "out").text = str(clip_out)

        # xmeml allows a single full `<file>` declaration reused via `<file id="...">` on
        # subsequent clipitems. Emit full details on the first, then self-close on the rest.
        if i == 0:
            file_ref = ElementTree.SubElement(clip, "file", id=FILE_ID)
            ElementTree.SubElement(file_ref, "name").text = video_name
            ElementTree.SubElement(file_ref, "pathurl").text = path_uri
            ElementTree.SubElement(file_ref, "duration").text = source_duration_frames
            file_rate = ElementTree.SubElement(file_ref, "rate")
            ElementTree.SubElement(file_rate, "timebase").text = str(timebase)
            ElementTree.SubElement(file_rate, "ntsc").text = ntsc
            media_ref = ElementTree.SubElement(file_ref, "media")
            video_ref = ElementTree.SubElement(media_ref, "video")
            clip_chars = ElementTree.SubElement(video_ref, "samplecharacteristics")
            ElementTree.SubElement(clip_chars, "width").text = str(width)
            ElementTree.SubElement(clip_chars, "height").text = str(height)
        else:
            ElementTree.SubElement(clip, "file", id=FILE_ID)

        link = ElementTree.SubElement(clip, "link")
        ElementTree.SubElement(link, "linkclipref").text = FILE_ID
        ElementTree.SubElement(link, "mediatype").text = "video"

    pretty_xml = minidom.parseString(ElementTree.tostring(root, encoding="unicode")).toprettyxml(
        indent="  "
    )
    output_file.write(pretty_xml)


# TODO: We have to export framerate as a float for OTIO's current format. When OTIO supports
# fractional timecodes, we should export the framerate as a rational number instead.
# https://github.com/AcademySoftwareFoundation/OpenTimelineIO/issues/190
@_open_output_file("OTIO")
def write_scene_list_otio(
    output_path: StrPath | BytePath | ty.TextIO,
    scene_list: SceneList,
    video_path: str | Path,
    frame_rate: Fraction,
    name: str | None = None,
    audio: bool = True,
    source_duration: FrameTimecode | None = None,
):
    """Writes the given list of scenes to `output_path` as an OTIO Timeline.1 JSON document.

    OTIO (OpenTimelineIO) timelines can be imported by many video editors.

    Arguments:
        output_path: Open text file or path to write the OTIO file to. Parent directories must
            exist. When a path is provided, the file is closed after writing.
        scene_list: List of scenes as pairs of FrameTimecodes.
        video_path: Path to the source video file; written into the output as an absolute path.
        frame_rate: Source frame rate as a rational `Fraction`. Exported as a float, as the
            current OTIO format does not support rational timings.
        name: Timeline name. Defaults to the stem of `video_path`.
        audio: If True (default), include an audio track alongside the video track.
        source_duration: Total duration of the source media. Written as the media reference's
            available range so NLEs can seek into the source. If None, the available range is
            left unspecified rather than inferred from the selected scenes.
    """
    # `_open_output_file` replaces filesystem paths with writable text streams.
    assert isinstance(output_path, _SupportsWrite)
    output_file = output_path
    video_path = Path(video_path)
    if name is None:
        name = video_path.stem

    video_base_name = video_path.name
    video_abs_path = str(video_path.absolute())
    fps = float(frame_rate)
    available_range = None
    if source_duration is not None:
        available_range = {
            "OTIO_SCHEMA": "TimeRange.1",
            "duration": {
                "OTIO_SCHEMA": "RationalTime.1",
                "rate": fps,
                "value": round(source_duration.seconds * fps, 6),
            },
            "start_time": {
                "OTIO_SCHEMA": "RationalTime.1",
                "rate": fps,
                "value": 0.0,
            },
        }

    # List of track mapping to resource type.
    # TODO(https://scenedetect.com/issues/497): Allow OTIO export without an audio track.
    track_list = {"Video 1": "Video"}
    if audio:
        track_list["Audio 1"] = "Audio"

    otio = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": name,
        "global_start_time": {
            "OTIO_SCHEMA": "RationalTime.1",
            "rate": fps,
            "value": 0.0,
        },
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "enabled": True,
            "children": [
                {
                    "OTIO_SCHEMA": "Track.1",
                    "name": track_name,
                    "enabled": True,
                    "children": [
                        {
                            "OTIO_SCHEMA": "Clip.2",
                            "name": video_base_name,
                            "source_range": {
                                "OTIO_SCHEMA": "TimeRange.1",
                                "duration": {
                                    "OTIO_SCHEMA": "RationalTime.1",
                                    "rate": fps,
                                    "value": round((end - start).seconds * fps, 6),
                                },
                                "start_time": {
                                    "OTIO_SCHEMA": "RationalTime.1",
                                    "rate": fps,
                                    "value": round(start.seconds * fps, 6),
                                },
                            },
                            "enabled": True,
                            "media_references": {
                                "DEFAULT_MEDIA": {
                                    "OTIO_SCHEMA": "ExternalReference.1",
                                    "name": video_base_name,
                                    "available_range": available_range,
                                    "available_image_bounds": None,
                                    "target_url": video_abs_path,
                                }
                            },
                            "active_media_reference_key": "DEFAULT_MEDIA",
                        }
                        for (start, end) in scene_list
                    ],
                    "kind": track_type,
                }
                for (track_name, track_type) in track_list.items()
            ],
        },
    }

    json.dump(otio, output_file, indent=4)
    output_file.write("\n")
