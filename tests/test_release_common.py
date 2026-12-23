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
"""Tests for release artifact helpers."""

import tempfile
import unittest
from pathlib import Path

from scripts._release_common import write_sha256sums


class Sha256SumsTest(unittest.TestCase):
    def test_write_sha256sums_uses_lf_and_sha256sum_format(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            sums_path = Path(tmp_dir) / "SHA256SUMS"
            msi_digest = "a" * 64
            zip_digest = "b" * 64

            write_sha256sums(
                sums_path,
                [
                    (msi_digest, "PySceneDetect-test-win64.msi"),
                    (zip_digest, "PySceneDetect-test-win64.zip"),
                ],
            )

            expected = (
                f"{msi_digest}  PySceneDetect-test-win64.msi\n"
                f"{zip_digest}  PySceneDetect-test-win64.zip\n"
            ).encode("utf-8")
            actual = sums_path.read_bytes()
            self.assertEqual(expected, actual)
            self.assertNotIn(b"\r", actual)


if __name__ == "__main__":
    unittest.main()
