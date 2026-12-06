# -*- coding: utf-8 -*-
"""统一质量门禁入口：收敛单元测试与离线评测，本地与 CI 使用同一套命令。

用法：
    uv run python scripts/run_checks.py --stage test         # 仅单元测试（默认，无外部依赖、不耗 token）
    uv run python scripts/run_checks.py --stage eval         # RAG 离线评测（需 LLM Key，产生 token）
    uv run python scripts/run_checks.py --stage agent-eval   # Agent 端到端评测（需 LLM Key）
    uv run python scripts/run_checks.py --stage all          # 全部：单元测试 + 两类评测
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_STAGES = {
    "test": ["uv", "run", "pytest", "-q"],
    "eval": ["uv", "run", "python", "scripts/run_eval.py", "--name", "baseline"],
    "agent-eval": ["uv", "run", "python", "scripts/run_agent_eval.py", "--name", "baseline"],
}


def _run(cmd: list) -> int:
    """在项目根执行一条命令并回显，返回退出码。"""
    print(f"$ {' '.join(cmd)}")
    return subprocess.call(cmd, cwd=ROOT)


def main() -> None:
    parser = argparse.ArgumentParser(description="travel-agent 统一质量门禁")
    parser.add_argument(
        "--stage", choices=["test", "eval", "agent-eval", "all"], default="test"
    )
    args = parser.parse_args()
    stages = ["test", "eval", "agent-eval"] if args.stage == "all" else [args.stage]
    for stage in stages:
        exit_code = _run(_STAGES[stage])
        if exit_code != 0:
            sys.exit(exit_code)  # 任一阶段失败即短路，门禁不通过


if __name__ == "__main__":
    main()
