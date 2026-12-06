# -*- coding: utf-8 -*-
"""通用缓存层：统一 get/set 接口，内置 TTL 过期与容量治理。

提供内存（LRU）与文件（JSON）两种实现，业务侧只依赖 ``CacheBase`` 抽象；
未来接入 Redis 时新增一个实现类即可，调用方代码无需改动。
"""
from __future__ import annotations

import json
import os
import re
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import Any, Optional


class CacheBase(ABC):
    """缓存抽象基类：所有实现都支持 TTL（秒）与最大条目数。"""

    def __init__(self, max_entries: int = 500, default_ttl: Optional[int] = None) -> None:
        self.max_entries = max_entries
        self.default_ttl = default_ttl

    @abstractmethod
    def get(self, key: str) -> Optional[Any]:
        """读取条目；不存在或已过期返回 None。"""

    @abstractmethod
    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """写入条目；ttl 为 None 时用 default_ttl，仍为 None 表示不过期。"""

    @abstractmethod
    def delete(self, key: str) -> None:
        """删除单个条目。"""

    @abstractmethod
    def purge_expired(self) -> None:
        """清理所有过期条目，并把条目数裁剪到 max_entries 以内。"""


class InMemoryCache(CacheBase):
    """进程内 LRU 缓存：有序字典按访问时间维护，超容量淘汰最久未使用。"""

    def __init__(self, max_entries: int = 500, default_ttl: Optional[int] = None) -> None:
        super().__init__(max_entries, default_ttl)
        self._store: OrderedDict[str, tuple[Any, Optional[float]]] = OrderedDict()

    def get(self, key: str) -> Optional[Any]:
        entry = self._store.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and expires_at <= time.time():
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return value

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        effective_ttl = self.default_ttl if ttl is None else ttl
        expires_at = time.time() + effective_ttl if effective_ttl else None
        self._store[key] = (value, expires_at)
        self._store.move_to_end(key)
        self._evict_if_needed()

    def delete(self, key: str) -> None:
        self._store.pop(key, None)

    def _evict_if_needed(self) -> None:
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def purge_expired(self) -> None:
        now = time.time()
        for key in list(self._store.keys()):
            _, expires_at = self._store[key]
            if expires_at is not None and expires_at <= now:
                self._store.pop(key, None)
        self._evict_if_needed()


class FileCache(CacheBase):
    """JSON 文件缓存：每个 key 一个文件，支持 TTL 与按修改时间的容量裁剪。

    兼容历史遗留：早期直接写入的"裸响应"文件（无包装结构）读取时原样返回、
    不过期；新写入统一使用 {"value": ..., "expires_at": ...} 包装。
    条目文件名固定为 64 位十六进制，借此与同目录的 usage.json 等其他文件区分。
    """

    _ENTRY_FILE_RE = re.compile(r"^[0-9a-f]{64}\.json$")

    def __init__(self, cache_dir: str, max_entries: int = 500,
                 default_ttl: Optional[int] = None) -> None:
        super().__init__(max_entries, default_ttl)
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)

    def _entry_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, f"{key}.json")

    def get(self, key: str) -> Optional[Any]:
        path = self._entry_path(key)
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return None
        if isinstance(data, dict) and "value" in data:
            expires_at = data.get("expires_at")
            if expires_at is not None and expires_at <= time.time():
                self.delete(key)
                return None
            return data["value"]
        # 历史遗留的裸格式：原样返回，不强制失效。
        return data

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        effective_ttl = self.default_ttl if ttl is None else ttl
        payload = {
            "value": value,
            "expires_at": (time.time() + effective_ttl) if effective_ttl else None,
        }
        with open(self._entry_path(key), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        self.purge_expired()

    def delete(self, key: str) -> None:
        try:
            os.remove(self._entry_path(key))
        except FileNotFoundError:
            pass

    def purge_expired(self) -> None:
        now = time.time()
        entries = []
        for name in os.listdir(self.cache_dir):
            if not self._ENTRY_FILE_RE.match(name):
                continue  # 跳过 usage.json 等非条目文件
            path = os.path.join(self.cache_dir, name)
            entries.append((path, os.path.getmtime(path)))
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                continue
            if isinstance(data, dict) and "value" in data:
                expires_at = data.get("expires_at")
                if expires_at is not None and expires_at <= now:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    entries.pop()
        # 超容量：按修改时间从旧到新删除。
        entries.sort(key=lambda item: item[1])
        while len(entries) > self.max_entries:
            path, _ = entries.pop(0)
            try:
                os.remove(path)
            except OSError:
                pass
