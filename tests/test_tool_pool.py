# -*- coding: utf-8 -*-
"""工具线程池复用测试：复用模块级池、超时语义保持不变。"""
import time
from concurrent.futures import ThreadPoolExecutor

from query_process.nodes import node_planner


def test_tool_execution_reuses_module_pool(monkeypatch):
    """两次调用都提交到同一个模块级池，函数内部不再新建 ThreadPoolExecutor。"""
    created = []
    real_init = ThreadPoolExecutor.__init__

    def spy_init(self, *args, **kwargs):
        created.append(self)
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(node_planner, "execute_tool", lambda *a: "done")
    monkeypatch.setattr(ThreadPoolExecutor, "__init__", spy_init)

    r1, t1 = node_planner._execute_tool_with_timeout("t", "{}", object(), 5)
    r2, t2 = node_planner._execute_tool_with_timeout("t", "{}", object(), 5)

    assert (r1, t1) == ("done", False)
    assert (r2, t2) == ("done", False)
    # spy 安装后未再新建任何线程池，证明两次调用复用模块级单例。
    assert created == []


def test_tool_timeout_returns_guard_message(monkeypatch):
    monkeypatch.setattr(node_planner, "execute_tool", lambda *a: time.sleep(1) or "slow")
    result, timed_out = node_planner._execute_tool_with_timeout(
        "slow", "{}", object(), 0.1
    )
    assert timed_out is True
    assert "工具执行超时" in result
