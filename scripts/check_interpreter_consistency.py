"""Check that the project interpreter has no stale travel_rag identity.

This script is intentionally dependency-free so it can diagnose a broken or
partially configured virtual environment.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VENV_ROOT = PROJECT_ROOT / ".venv"
EXPECTED_SDK_NAME = "Python 3.11 (travel_agent)"
STALE_MARKER = "travel_rag"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def main() -> int:
    runtime_files = [
        VENV_ROOT / "pyvenv.cfg",
        *sorted(VENV_ROOT.glob("Scripts/activate*")),
        PROJECT_ROOT / ".idea" / "misc.xml",
        PROJECT_ROOT / ".idea" / "travel_agent.iml",
    ]
    stale_files = [
        str(path.relative_to(PROJECT_ROOT))
        for path in runtime_files
        if STALE_MARKER.casefold() in read_text(path).casefold()
    ]

    executable = Path(sys.executable).resolve()
    expected_executable = (VENV_ROOT / "Scripts" / "python.exe").resolve()
    checks = {
        "project_name_is_travel_agent": PROJECT_ROOT.name == "travel_agent",
        "running_project_venv": executable == expected_executable,
        "venv_prompt_is_travel_agent": "prompt = travel_agent" in read_text(
            VENV_ROOT / "pyvenv.cfg"
        ),
        "ide_uses_travel_agent_sdk": EXPECTED_SDK_NAME
        in read_text(PROJECT_ROOT / ".idea" / "misc.xml"),
        "no_stale_runtime_identity": not stale_files,
    }
    payload = {
        "project_root": str(PROJECT_ROOT),
        "python_executable": str(executable),
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "stale_runtime_files": stale_files,
        "checks": checks,
        "ok": all(checks.values()),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
