#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2020 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""PySceneDetect scenedetect.platform Tests

This file includes unit tests for the scenedetect.platform module, containing
all platform/library/OS-specific compatibility fixes.
"""

import os
import platform
import subprocess
from pathlib import Path

import pytest

from scenedetect.platform import (
    CommandTooLong,
    get_and_create_path,
    get_ffmpeg_version,
    get_file_name,
    get_mkvmerge_version,
    get_system_version_info,
    invoke_command,
    is_url,
)


def test_invoke_command():
    """Ensures the function exists and is callable without throwing
    an exception."""
    if platform.system() == "Windows":
        invoke_command(["cmd"])
    else:
        invoke_command(["echo"])


def test_long_command():
    """[Windows Only] Ensures that a command string too large to be handled
    is translated to the correct exception for error handling.
    """
    if platform.system() == "Windows":
        with pytest.raises(CommandTooLong):
            invoke_command(["x" * 2**15])


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/tmp/foo.bar", "foo"),
        ("foo.bar", "foo"),
        ("foo", "foo"),
        ("https://example.com/videos/clip.mp4", "clip"),
        # Query strings and fragments are not part of the name, even if they contain a "." or "/".
        ("https://example.com/videos/clip.mp4?token=1.2&dir=a/b", "clip"),
        ("https://example.com/videos/clip.mp4#t=10", "clip"),
        ("https://example.com/videos/clip.mp4/", "clip"),
        ("https://example.com/videos/my%20clip.mp4", "my clip"),
        ("rtsp://user:pass@192.168.0.1:554/live/stream1", "stream1"),
        # No path component: fall back to the host, which must stay a valid file name.
        ("https://example.com", "example.com"),
        ("https://example.com/", "example.com"),
        ("rtsp://192.168.0.1:554", "192.168.0.1_554"),
        ("rtsp://user:pass@192.168.0.1:554", "192.168.0.1_554"),
        # Neither a path nor a host to derive a name from.
        ("rtsp://", ""),
        ("rtsp://:554", ""),
        # Percent-encoded separators must not survive decoding (#684).
        ("https://example.com/videos/..%2f..%2fclip.mp4", "clip"),
        ("https://example.com/videos/..%5C..%5Cclip.mp4", "clip"),
        ("https://example.com/videos/%2Fetc%2Fclip.mp4", "clip"),
        # A ":" would start a drive letter on Windows.
        ("https://example.com/videos/C%3Aclip.mp4", "C_clip"),
        # A name made only of dots refers to a directory.
        ("https://example.com/videos/%2e%2e.mp4", ""),
    ],
)
def test_get_file_name_without_extension(path: str, expected: str):
    assert get_file_name(path, include_extension=False) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/tmp/foo.bar", "foo.bar"),
        ("https://example.com/videos/clip.mp4?token=1", "clip.mp4"),
        ("https://example.com/", "example.com"),
        ("https://example.com/videos/..%2f..%2fclip.mp4", "clip.mp4"),
        ("https://example.com/videos/%2e%2e", ""),
    ],
)
def test_get_file_name_with_extension(path: str, expected: str):
    assert get_file_name(path, include_extension=True) == expected


@pytest.mark.parametrize("name", ["..%2f..%2fclip.mp4", "..%5c..%5cclip.mp4", "%2e%2e.mp4"])
def test_url_file_name_stays_in_output_directory(tmp_path, name: str):
    output_dir = tmp_path / "a" / "output"
    video_name = get_file_name(f"https://example.com/videos/{name}", include_extension=False)

    path = get_and_create_path(os.path.join(video_name, "scenes.csv"), output_dir)

    assert Path(path).resolve().is_relative_to(output_dir.resolve())


def test_is_url():
    assert is_url("https://example.com/clip.mp4")
    assert is_url("rtsp://192.168.0.1:554/live")
    assert not is_url("/tmp/clip.mp4")
    assert not is_url(r"C:\videos\clip.mp4")
    assert not is_url("img_%04d.jpg")


def test_get_mkvmerge_version_parses_output(monkeypatch):
    """The version string is parsed out of mkvmerge's output."""
    monkeypatch.setattr(
        subprocess, "check_output", lambda args, **kwargs: "mkvmerge v82.0 ('Doom') 64-bit\n"
    )

    assert get_mkvmerge_version() == "v82.0 ('Doom') 64-bit"


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory", "mkvmerge"),
        PermissionError(13, "Permission denied", "mkvmerge"),
        OSError(8, "Exec format error", "mkvmerge"),
        subprocess.CalledProcessError(127, ["mkvmerge", "--version"]),
    ],
    ids=["missing", "not-executable", "exec-format-error", "exits-with-error"],
)
def test_get_mkvmerge_version_unusable_binary(monkeypatch, error):
    """A binary that is present but does not work is reported as not installed."""

    def raise_error(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "check_output", raise_error)

    assert get_mkvmerge_version() is None


def test_get_ffmpeg_version_exits_with_error(monkeypatch):
    """An ffmpeg that starts but exits with an error is reported as not installed."""

    def raise_error(args, **kwargs):
        raise subprocess.CalledProcessError(127, args)

    monkeypatch.setattr(subprocess, "call", lambda args, **kwargs: 127)
    monkeypatch.setattr(subprocess, "check_output", raise_error)

    assert get_ffmpeg_version() is None


def test_version_info_reports_unusable_mkvmerge(monkeypatch):
    """`scenedetect version` still renders when mkvmerge exists but cannot be executed."""
    check_output = subprocess.check_output

    def raise_for_mkvmerge(args, **kwargs):
        if args[0] == "mkvmerge":
            raise PermissionError(13, "Permission denied", "mkvmerge")
        return check_output(args=args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", raise_for_mkvmerge)

    row = next(
        line for line in get_system_version_info().splitlines() if line.startswith("mkvmerge")
    )

    assert row.split()[-2:] == ["Not", "Installed"]
