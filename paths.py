# -*- coding: utf-8 -*-
"""运行时目录定位：打包成 exe 后以 exe 所在目录为准，源码运行时以本文件目录为准。"""
import os
import sys

APP_NAME = "监控室的老大爷"
VERSION = "1.4.8"


def _base_dir():
    env = os.environ.get("BILINOTIFY_HOME")
    if env:
        return os.path.abspath(env)
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = _base_dir()
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
STATE_FILE = os.path.join(BASE_DIR, "state.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
BUNDLE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
