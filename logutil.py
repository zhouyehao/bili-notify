# -*- coding: utf-8 -*-
"""日志初始化：滚动文件 logs/app.log + 控制台输出。"""
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

_FMT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


def setup_logging(log_dir, level=logging.INFO, console=True):
    """幂等初始化根日志器，返回根日志器。"""
    os.makedirs(log_dir, exist_ok=True)
    root = logging.getLogger()
    if getattr(root, "_bilinotify_ready", False):
        return root
    root.setLevel(level)
    fmt = logging.Formatter(_FMT, _DATEFMT)

    fh = RotatingFileHandler(os.path.join(log_dir, "app.log"), maxBytes=2_000_000,
                             backupCount=4, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)

    if console and sys.stdout is not None:
        try:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            root.addHandler(sh)
        except Exception:  # noqa: BLE001
            pass
    root._bilinotify_ready = True  # type: ignore[attr-defined]
    return root
