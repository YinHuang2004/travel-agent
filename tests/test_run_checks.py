# -*- coding: utf-8 -*-
"""统一质量门禁入口测试：验证编排逻辑与失败短路，mock subprocess 不真实执行。"""
import pytest

from scripts import run_checks


def test_stages_are_defined():
    assert set(run_checks._STAGES) == {"test", "eval", "agent-eval"}
    assert run_checks._STAGES["test"][:2] == ["uv", "run"]


def test_all_stage_runs_three_commands(monkeypatch):
    called = []
    monkeypatch.setattr(
        run_checks.subprocess, "call", lambda cmd, cwd: called.append(cmd) or 0
    )
    monkeypatch.setattr(run_checks.sys, "argv", ["run_checks.py", "--stage", "all"])
    run_checks.main()
    assert len(called) == 3


def test_failure_short_circuits(monkeypatch):
    monkeypatch.setattr(run_checks.subprocess, "call", lambda cmd, cwd: 1)
    monkeypatch.setattr(run_checks.sys, "argv", ["run_checks.py", "--stage", "all"])
    with pytest.raises(SystemExit):
        run_checks.main()
