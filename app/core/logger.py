# -*- coding: utf-8 -*-
"""loguru 日志：控制台 + 文件双输出。"""
import os
import sys

from loguru import logger

from app.conf.settings import BASE_DIR

LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

logger.remove()
logger.add(sys.stdout, level="INFO", enqueue=True,
           format="<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | <cyan>{name}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>")
logger.add(os.path.join(LOG_DIR, "travel_agent_{time:YYYY-MM-DD}.log"),
           level="DEBUG", rotation="10 MB", retention="7 days", encoding="utf-8", enqueue=True)

__all__ = ["logger"]
