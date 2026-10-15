# -*- coding: utf-8 -*-
"""命令行：执行知识库导入。用法：python scripts/run_import.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from import_process.graph import run_import  # noqa: E402

if __name__ == "__main__":
    run_import()
