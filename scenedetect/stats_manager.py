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
"""``scenedetect.stats_manager`` Module

This module contains the :class:`StatsManager` class, which provides a key-value store for each
:class:`SceneDetector <scenedetect.detector.SceneDetector>` to write the metrics calculated
for each frame. The :class:`StatsManager` must be registered to a
:class:`SceneManager <scenedetect.scene_manager.SceneManager>` upon construction.

The entire :class:`StatsManager` can be :meth:`saved to <StatsManager.save_to_csv>` a
human-readable CSV file, allowing for precise determination of the ideal threshold (or other
detection parameters) for the given input.
"""

import csv
import os
import os.path
import typing as ty
import warnings
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path

from scenedetect._frame_timecode import FrameTimecode
from scenedetect.common import FramePosition, Timecode
from scenedetect.platform import StrPath

logger = getLogger("pyscenedetect")

##
## StatsManager CSV File Column Names (Header Row)
##

COLUMN_NAME_FRAME_NUMBER = "Frame Number"
"""Name of column containing frame numbers in the statsfile CSV."""

COLUMN_NAME_TIMECODE = "Timecode"
"""Name of column containing timecodes in the statsfile CSV."""

##
## StatsManager Exceptions
##


@dataclass(slots=True)
class _FrameStats:
    metrics: dict[str, float]
    timecode: Timecode | None = None


class FrameMetricRegistered(Exception):
    """[DEPRECATED - DO NOT USE] No longer used.

    :meta private:
    """

    pass


class FrameMetricNotRegistered(Exception):
    """[DEPRECATED - DO NOT USE] No longer used.

    :meta private:
    """

    pass


class StatsFileCorrupt(Exception):
    """Raised when frame metrics/stats could not be loaded from a provided CSV file."""

    def __init__(
        self, message: str = "Could not load frame metric data data from passed CSV file."
    ):
        super().__init__(message)


##
## StatsManager Class Implementation
##


# TODO(v1.0): Relax restriction on metric types only being float or int when loading from disk
# is fully deprecated.
def _frame_number(frame: int | FramePosition | FrameTimecode) -> int:
    # TODO(v0.9): Remove `FrameTimecode` with the shim.
    return frame.frame_number if isinstance(frame, (FramePosition, FrameTimecode)) else frame


class StatsManager:
    """Provides a key-value store for frame metrics/calculations which can be used
    for two-pass detection algorithms, as well as saving stats to a CSV file.

    Analyzing a statistics CSV file is also very useful for finding the optimal
    algorithm parameters for certain detection methods. Additionally, the data
    may be plotted by a graphing module (e.g. matplotlib) by obtaining the
    metric of interest for a series of frames by iteratively calling get_metrics(),
    after having called the detect_scenes(...) method on the SceneManager object
    which owns the given StatsManager instance.

    Only metrics consisting of `float` or `int` should be used currently.
    """

    def __init__(self, base_timecode: ty.Any = None):
        """Initialize a new StatsManager.

        Arguments:
            base_timecode: [DEPRECATED] Not used.
        """
        # TODO(v0.9): Remove with the `FrameTimecode` shim.
        if base_timecode is not None:
            warnings.warn("`base_timecode` is not used.", DeprecationWarning, stacklevel=2)
        # Frame metrics keyed by either an `int` frame number.
        self._frame_metrics: dict[int, _FrameStats] = dict()
        self._metric_keys: set[str] = set()
        self._metrics_updated: bool = False  # Flag indicating if metrics require saving.

    @property
    def metric_keys(self) -> ty.Iterable[str]:
        return self._metric_keys

    def register_metrics(self, metric_keys: ty.Iterable[str]) -> None:
        """Register a list of metric keys that will be used by the detector."""
        self._metric_keys = self._metric_keys.union(set(metric_keys))

    # TODO(https://scenedetect.com/issues/507): We should support the dictionary protocol instead
    # of using this bespoke interface. It would be useful for Pandas compatibility as well.
    def get_metrics(
        self, frame: int | FramePosition | FrameTimecode, metric_keys: ty.Iterable[str]
    ) -> list[ty.Any]:
        """Return the requested statistics/metrics for a given timecode.

        Returns:
            A list containing the requested frame metrics for the given frame number, ordered as
            they are in `metric_keys`.
        """
        frame_number = _frame_number(frame)
        stats = self._frame_metrics.get(frame_number)
        metrics = stats.metrics if stats is not None else dict()
        return [metrics.get(metric_key) for metric_key in metric_keys]

    def set_metrics(
        self, frame: int | FramePosition | FrameTimecode, metric_kv_dict: dict[str, ty.Any]
    ) -> None:
        """Set Metrics: Sets the provided statistics/metrics for a given frame.

        Arguments:
            frame: Frame to set metrics for.
            metric_kv_dict: Key value mapping of metrics to their values for `frame`.
        """
        frame_number = _frame_number(frame)
        stats = self._frame_metrics.get(frame_number)
        if stats is None:
            stats = _FrameStats(metrics=dict())
            self._metrics_updated = True

        if stats.timecode is None and isinstance(frame, (FramePosition, FrameTimecode)):
            stats.timecode = frame.timecode
            self._metrics_updated = True

        for key, value in metric_kv_dict.items():
            if key not in stats.metrics or stats.metrics[key] != value:
                stats.metrics[key] = value
                self._metrics_updated = True

        self._frame_metrics[frame_number] = stats

    def metrics_exist(
        self, frame: int | FramePosition | FrameTimecode, metric_keys: ty.Iterable[str]
    ) -> bool:
        """Metrics Exist: Checks if the given metrics/stats exist for the given frame.

        Returns:
            bool: True if the given metric keys exist for the frame, False otherwise.
        """
        frame_number = _frame_number(frame)
        stats = self._frame_metrics.get(frame_number)
        metrics = stats.metrics if stats is not None else dict()
        return all(metric_key in metrics for metric_key in metric_keys)

    def to_dict(self) -> dict[int, dict[str, ty.Any]]:
        """Convert all stored metrics to a plain Python dictionary.

        Keys are zero-based frame ordinals. Metrics set with a ``FramePosition`` are
        stored under its ``frame_number``; integer keys are included as well.

        Example::

            pandas.DataFrame.from_dict(stats_manager.to_dict(), orient="index")

        Returns:
            Stored frame keys mapped to shallow copies of their metrics, in ascending order.
        """
        return {
            frame_number: self._frame_metrics[frame_number].metrics.copy()
            for frame_number in sorted(self._frame_metrics)
        }

    def is_save_required(self) -> bool:
        """Is Save Required: Checks if the stats have been updated since loading.

        Returns:
            bool: True if there are frame metrics/statistics not yet written to disk,
            False otherwise.
        """
        return self._metrics_updated

    def save_to_csv(
        self,
        csv_file: StrPath | ty.TextIO,
        force_save=True,
    ) -> None:
        """Save To CSV: Saves all frame metrics stored in the StatsManager to a CSV file.

        Arguments:
            csv_file: A file handle opened in write mode (e.g. open('...', 'w')) or a path as str.
            force_save: If True, writes metrics out even if an update is not required.

        Raises:
            OSError: If `path` cannot be opened or a write failure occurs.
        """
        if not (force_save or self.is_save_required()):
            logger.info("No metrics to write.")
            return

        # If we get a path instead of an open file handle, recursively call ourselves
        # again but with file handle instead of path.
        if isinstance(csv_file, (str, bytes, Path, os.PathLike)):
            with open(csv_file, "w") as file:
                self.save_to_csv(csv_file=file, force_save=force_save)
                return
        # csv_file is now narrowed to ty.TextIO (the path branch returned above).

        csv_writer = csv.writer(csv_file, lineterminator="\n")
        metric_keys = sorted(list(self._metric_keys))
        csv_writer.writerow([COLUMN_NAME_FRAME_NUMBER, COLUMN_NAME_TIMECODE, *metric_keys])
        frame_keys = sorted(self._frame_metrics)
        logger.info("Writing %d frames to CSV...", len(frame_keys))
        for frame_number in frame_keys:
            stats = self._frame_metrics[frame_number]
            csv_writer.writerow(
                [
                    frame_number + 1,
                    stats.timecode.get_timecode() if stats.timecode is not None else "",
                    *self.get_metrics(frame_number, metric_keys),
                ]
            )

    @staticmethod
    def valid_header(row: list[str]) -> bool:
        """Check that the given CSV row is a valid header for a statsfile.

        Arguments:
            row: A row decoded from the CSV reader.

        Returns:
            True if `row` is a valid statsfile header, False otherwise.
        """
        if not row or not len(row) >= 2:
            return False
        return not (row[0] != COLUMN_NAME_FRAME_NUMBER or row[1] != COLUMN_NAME_TIMECODE)

    # TODO(v1.0): Create a replacement for a calculation cache that functions like load_from_csv
    # did, but is better integrated with detectors for cached calculations instead of statistics.
    def load_from_csv(self, csv_file: StrPath | bytes | ty.TextIO) -> int | None:
        """[DEPRECATED] DO NOT USE

        Load all metrics stored in a CSV file into the StatsManager instance. Will be removed in a
        future release after becoming a no-op.

        Arguments:
            csv_file: A file handle opened in read mode (e.g. open('...', 'r')) or a path as str.

        Returns:
            int or None: Number of frames/rows read from the CSV file, or None if the
            input file was blank or could not be found.

        Raises:
            StatsFileCorrupt: Stats file is corrupt and can't be loaded, or wrong file
                was specified.

        :meta private:
        """
        # TODO: Make this an error, then make load_from_csv() a no-op, and finally, remove it.
        logger.warning("load_from_csv() is deprecated and will be removed in a future release.")

        # If we get a path instead of an open file handle, check that it exists, and if so,
        # recursively call ourselves again but with file set instead of path.
        if isinstance(csv_file, (str, bytes, os.PathLike)):
            if os.path.exists(csv_file):
                with open(csv_file) as file:
                    return self.load_from_csv(csv_file=file)
            # Path doesn't exist.
            return None

        # If we get here, file is a valid file handle in read-only text mode.
        csv_reader = csv.reader(csv_file, lineterminator="\n")
        # First Row: Frame Num, Timecode, [metrics...]
        try:
            row = next(csv_reader)
            # Backwards compatibility for previous versions of statsfile
            # which included an additional header row.
            if not self.valid_header(row):
                row = next(csv_reader)
        except StopIteration:
            # If the file is blank or we couldn't decode anything, assume the file was empty.
            return None
        if not self.valid_header(row):
            raise StatsFileCorrupt()
        num_cols = len(row)
        num_metrics = num_cols - 2
        if not num_metrics > 0:
            raise StatsFileCorrupt("No metrics defined in CSV file.")
        loaded_metrics = list(row[2:])
        num_frames = 0
        for row in csv_reader:
            metric_dict = {}
            if not len(row) == num_cols:
                raise StatsFileCorrupt("Wrong number of columns detected in stats file row.")
            frame_number = int(row[0])
            # Switch from 1-based to 0-based frame numbers.
            if frame_number > 0:
                frame_number -= 1

            for i, metric in enumerate(row[2:]):
                if metric and metric != "None":
                    try:
                        metric_dict[loaded_metrics[i]] = float(metric)
                    except ValueError:
                        raise StatsFileCorrupt(
                            f"Corrupted value in stats file: {metric}"
                        ) from ValueError
            self.set_metrics(frame_number, metric_dict)
            num_frames += 1
        self._metric_keys = self._metric_keys.union(set(loaded_metrics))
        logger.info("Loaded %d metrics for %d frames.", num_metrics, num_frames)
        self._metrics_updated = False
        return num_frames
