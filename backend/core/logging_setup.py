"""Retain application and server diagnostics for launches without a console."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .paths import is_reparse_point


LOG_FILENAME = "app.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3


@contextmanager
def application_logging(log_dir: Path) -> Iterator[None]:
    log_dir.mkdir(parents=True, exist_ok=True)
    destination = log_dir / LOG_FILENAME
    if is_reparse_point(log_dir.lstat()) or (
        destination.is_symlink() or (destination.exists() and is_reparse_point(destination.lstat()))
    ):
        raise OSError("应用日志目录和文件须使用实际位置。")
    handler = RotatingFileHandler(
        destination, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8",
    )
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))

    root = logging.getLogger()
    previous_level = root.level
    if previous_level > logging.INFO:
        root.setLevel(logging.INFO)
    targets = [root]
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not logger.propagate:
            targets.append(logger)
    for logger in targets:
        logger.addHandler(handler)
    try:
        yield
    finally:
        for logger in targets:
            logger.removeHandler(handler)
        handler.close()
        if previous_level > logging.INFO and root.level == logging.INFO:
            root.setLevel(previous_level)
