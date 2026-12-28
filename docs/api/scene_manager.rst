
.. _scenedetect-scene_manager:

-------------
Scene Manager
-------------

.. automodule:: scenedetect.scene_manager
   :no-members:

.. seealso::

   Command line equivalents of :class:`~scenedetect.scene_manager.SceneManager` settings:

   - :option:`--crop <scenedetect --crop>`: :attr:`~scenedetect.scene_manager.SceneManager.crop`
   - :option:`-d/--downscale <scenedetect -d>`: :attr:`~scenedetect.scene_manager.SceneManager.downscale`, :attr:`~scenedetect.scene_manager.SceneManager.auto_downscale`
   - :option:`-fs/--frame-skip <scenedetect -fs>`: :meth:`~scenedetect.scene_manager.SceneManager.detect_scenes` ``frame_skip``
   - :ref:`time <command-time>`: :meth:`~scenedetect.scene_manager.SceneManager.detect_scenes` ``duration``, ``end_time``
   - :option:`-s/--stats <scenedetect -s>`: :class:`~scenedetect.stats_manager.StatsManager`

Downscaling
-----------

By default, the scene manager chooses a scale for each detector after cropping.
Content, adaptive, histogram and threshold detection use the video resolution to
choose a factor. Hash detection resizes the original crop directly for the DCT.
This can change hash distances and cuts compared with earlier versions.

Set :attr:`~scenedetect.detector.SceneDetector.downscale` on a detector before
calling :meth:`~scenedetect.scene_manager.SceneManager.detect_scenes` or
:func:`~scenedetect.detect`. Use ``None`` for resolution-based scaling (including
the previous behavior of ``HashDetector``), ``1`` for the original crop, or a larger
integer for a fixed factor. Detectors using the same factor share one image per frame.
Each scale is computed from the original crop before any detector runs. A callback
receives the image at the emitting detector's scale, including for delayed cuts.
Treat it as read-only and use ``frame.copy()`` before making changes. For a fade,
the manager may need to retain frames until the next threshold crossing.

:class:`~scenedetect.stats_manager.StatsManager` stores one value per frame and
metric name. With statistics enabled, detectors sharing a metric name must use the
same effective factor. For example, two content detectors using different factors
would both write ``content_val``, so detection raises ``ValueError`` before reading
any frames. Use separate passes with separate stats managers to compare scales.
Threshold detection measures ``average_rgb`` from the actual image on every pass,
including when a manual override changes the resolution.

.. code:: python

    from scenedetect import ContentDetector, HashDetector, SceneManager

    manager = SceneManager()
    content = ContentDetector()
    content.downscale = 3
    manager.add_detector(content)
    manager.add_detector(HashDetector())  # Uses the original crop.

To override **all** detectors, set ``manager.auto_downscale = False`` and then
``manager.downscale = 2``, for example. Setting only ``manager.downscale`` leaves
automatic mode enabled and logs a warning. On the CLI, a positive ``-d N`` or
``[global] downscale`` selects manual mode. Use ``1`` to disable scaling or
``0`` for automatic mode. The command line takes precedence over the config file.

SceneManager
------------

.. autoclass:: scenedetect.scene_manager.SceneManager
   :members:


Functions
---------

.. autofunction:: scenedetect.scene_manager.get_scenes_from_cuts

.. autofunction:: scenedetect.scene_manager.expand_scenes_to_bounds

.. autofunction:: scenedetect.scene_manager.compute_downscale_factor


Constants
---------

.. autodata:: scenedetect.scene_manager.DEFAULT_MIN_WIDTH

.. autodata:: scenedetect.scene_manager.MAX_FRAME_QUEUE_LENGTH

.. autodata:: scenedetect.scene_manager.MAX_FRAME_SIZE_ERRORS

.. autodata:: scenedetect.scene_manager.PROGRESS_BAR_DESCRIPTION
