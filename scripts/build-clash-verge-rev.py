#!/usr/bin/env python3
"""兼容入口：委托 scripts/build-rules.py 编译规则产物（含 clash-verge-rev/global-override.js）。"""
from __future__ import annotations

import runpy
from pathlib import Path

if __name__ == '__main__':
    runpy.run_path(str(Path(__file__).resolve().with_name('build-rules.py')), run_name='__main__')
