# -*- coding: utf-8 -*-
"""通用缓存层测试：内存 LRU 与文件缓存的 TTL、容量治理和历史格式兼容。"""
import json

from app.core.cache import FileCache, InMemoryCache


# ---- 内存缓存 ----

def test_in_memory_set_get():
    cache = InMemoryCache()
    cache.set("a", {"x": 1})
    assert cache.get("a") == {"x": 1}
    assert cache.get("missing") is None


def test_in_memory_ttl_expires(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr("app.core.cache.time.time", lambda: clock["now"])
    cache = InMemoryCache(default_ttl=10)
    cache.set("a", 1)
    assert cache.get("a") == 1
    clock["now"] += 11
    assert cache.get("a") is None


def test_in_memory_lru_eviction():
    cache = InMemoryCache(max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.get("a")            # 访问 a，使 b 成为最久未使用
    cache.set("c", 3)         # 淘汰 b
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3


# ---- 文件缓存 ----

def test_file_cache_set_get(tmp_path):
    cache = FileCache(str(tmp_path))
    key = "a" * 64
    cache.set(key, {"y": 2})
    assert cache.get(key) == {"y": 2}
    assert cache.get("z" * 64) is None


def test_file_cache_ttl_expires(tmp_path, monkeypatch):
    monkeypatch.setattr("app.core.cache.time.time", lambda: 1000.0)
    cache = FileCache(str(tmp_path), default_ttl=10)
    key = "b" * 64
    cache.set(key, 1)
    monkeypatch.setattr("app.core.cache.time.time", lambda: 1011.0)
    assert cache.get(key) is None


def test_file_cache_legacy_bare_format(tmp_path):
    key = "c" * 64
    with open(tmp_path / f"{key}.json", "w", encoding="utf-8") as f:
        json.dump({"raw": True}, f)   # 早期裸响应，无 value 包装
    cache = FileCache(str(tmp_path))
    assert cache.get(key) == {"raw": True}


def test_file_cache_prunes_and_skips_other_files(tmp_path):
    (tmp_path / "usage.json").write_text("{}", encoding="utf-8")  # 非条目文件须保留
    cache = FileCache(str(tmp_path), max_entries=2)
    for i in range(3):
        cache.set(f"{i:064d}", i)
    cache.purge_expired()
    assert (tmp_path / "usage.json").exists()
    entry_files = [p for p in tmp_path.glob("*.json") if p.name != "usage.json"]
    assert len(entry_files) == 2
