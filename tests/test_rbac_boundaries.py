# -*- coding: utf-8 -*-
"""用户/管理员边界回归：离线、无模型、无外部服务。"""
from scripts.run_rbac_lab import run


def test_public_registration_and_admin_boundaries():
    report = run("fixed")
    failures = [item for item in report["results"] if not item["passed"]]
    assert failures == []
