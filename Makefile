# 统一质量入口（Ubuntu / CI 使用）。Windows 未安装 make 时，可直接执行
# `uv run python scripts/run_checks.py --stage <stage>`，命令完全一致。
.PHONY: test eval agent-eval all

test:
	uv run python scripts/run_checks.py --stage test

eval:
	uv run python scripts/run_checks.py --stage eval

agent-eval:
	uv run python scripts/run_checks.py --stage agent-eval

all:
	uv run python scripts/run_checks.py --stage all
