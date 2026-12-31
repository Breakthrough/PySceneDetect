#
#            PySceneDetect: Python-Based Video Scene Detector
#   -------------------------------------------------------------------
#     [  Site:    https://scenedetect.com                           ]
#     [  Docs:    https://scenedetect.com/docs/                     ]
#     [  Github:  https://github.com/Breakthrough/PySceneDetect/    ]
#
# Copyright (C) 2016 Brandon Castellano <http://www.bcastell.com>.
# PySceneDetect is licensed under the BSD 3-Clause License; see the
# included LICENSE file, or visit one of the above pages for details.
#
"""Entry point for PySceneDetect's command-line interface."""

from logging import getLogger

from scenedetect._cli import scenedetect
from scenedetect._cli.context import CliContext
from scenedetect._cli.controller import run_scenedetect
from scenedetect.platform import DEBUG_MODE, FakeTqdmLoggingRedirect, logging_redirect_tqdm


def main():
    """PySceneDetect command-line interface (CLI) entry point."""
    context = CliContext()
    try:
        scenedetect.main(obj=context)
    except SystemExit as exit:
        if exit.code != 0 or not context.commands_completed:
            raise

    logger = getLogger("pyscenedetect")
    # Ensure log messages don't conflict with any progress bars. If we're in quiet mode, where
    # no progress bars get created, we instead create a fake context manager. This is done here
    # to avoid needing a separate context manager at each point a progress bar is created.
    log_redirect = (
        FakeTqdmLoggingRedirect() if context.quiet_mode else logging_redirect_tqdm(loggers=[logger])
    )

    with log_redirect:
        try:
            success = run_scenedetect(context)
        except KeyboardInterrupt:
            logger.info("Stopped.")
            if DEBUG_MODE:
                raise
            raise SystemExit(1) from None
        except BaseException as ex:
            if DEBUG_MODE:
                raise
            logger.critical("ERROR: Unhandled exception:", exc_info=ex)
            raise SystemExit(1) from ex
    if not success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
