#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2026 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""PySceneDetect Import Tests

Ensures the core modules can be imported without OpenCV, so they can later ship in a package that
does not depend on a specific OpenCV variant (https://scenedetect.com/issues/601).
"""

import subprocess
import sys

import cv2
import pytest

import scenedetect
import scenedetect.output
import scenedetect.scene_manager
from scenedetect.common import Interpolation

# Modules that must not import OpenCV.
CORE_MODULES = [
    "scenedetect.common",
    "scenedetect.detector",
    "scenedetect.platform",
    "scenedetect.scene_manager",
    "scenedetect.stats_manager",
    "scenedetect.video_stream",
]

# Imports the modules given as arguments with OpenCV blocked. The package `__init__` still imports
# OpenCV, so the modules are loaded from a bare `scenedetect` package instead.
IMPORT_WITHOUT_OPENCV = """
import importlib
import importlib.abc
import sys
import types


class BlockOpenCV(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "cv2":
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, BlockOpenCV())
package = types.ModuleType("scenedetect")
package.__path__ = [sys.argv[1]]
sys.modules["scenedetect"] = package
for module in sys.argv[2:]:
    importlib.import_module(module)
assert "cv2" not in sys.modules
"""


def _import_without_opencv(*modules: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", IMPORT_WITHOUT_OPENCV, scenedetect.__path__[0], *modules],
        capture_output=True,
        text=True,
    )


def test_core_modules_import_without_opencv():
    result = _import_without_opencv(*CORE_MODULES)
    assert result.returncode == 0, result.stderr


def test_import_without_opencv_blocks_cv2():
    """Make sure the test above would catch a module that imports OpenCV."""
    result = _import_without_opencv("scenedetect.backends.opencv")
    assert result.returncode != 0
    assert "No module named 'cv2'" in result.stderr


@pytest.mark.parametrize("interpolation", list(Interpolation))
def test_interpolation_matches_opencv(interpolation: Interpolation):
    assert interpolation.value == getattr(cv2, f"INTER_{interpolation.name}")


def test_scene_manager_output_reexports():
    """The `scenedetect.output` names that `scenedetect.scene_manager` re-exported for v0.6
    compatibility must keep working until they are removed in v0.8."""
    from scenedetect.scene_manager import save_images, write_scene_list, write_scene_list_html

    assert save_images is scenedetect.output.save_images
    assert write_scene_list is scenedetect.output.write_scene_list
    assert write_scene_list_html is scenedetect.output.write_scene_list_html
    with pytest.raises(AttributeError):
        _ = scenedetect.scene_manager.does_not_exist
    with pytest.raises(AttributeError):
        _ = scenedetect.scene_manager._open_output_file
