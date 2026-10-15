# -*- coding: utf-8 -*-
"""导入任务管理：任务状态追踪（对应需求"导入过程支持任务状态追踪"）。"""
import threading
import time
import uuid
from typing import Dict, List, Optional

_tasks: Dict[str, Dict] = {}
_lock = threading.Lock()


def create_task(total_files: int) -> str:
    task_id = f"import_{uuid.uuid4().hex[:8]}"
    with _lock:
        _tasks[task_id] = {
            "task_id": task_id,
            "status": "running",          # running / success / failed
            "total": total_files,
            "processed": 0,
            "current_file": "",
            "chunks": 0,
            "errors": [],                 # 单文件失败不影响整体（鲁棒性要求）
            "started_at": time.time(),
            "finished_at": None,
        }
    return task_id


def update_task(task_id: str, **kwargs) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task.update(kwargs)


def mark_file_done(task_id: str, file_name: str, chunks: int) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task["processed"] += 1
        task["current_file"] = file_name
        task["chunks"] += chunks


def mark_file_error(task_id: str, file_name: str, err: str) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task["errors"].append({"file": file_name, "error": str(err)[:200]})


def finish_task(task_id: str, status: str) -> None:
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task["status"] = status
        task["finished_at"] = time.time()


def get_task(task_id: str) -> Optional[Dict]:
    with _lock:
        task = _tasks.get(task_id)
        return dict(task) if task else None


def list_tasks() -> List[Dict]:
    with _lock:
        return [dict(t) for t in _tasks.values()]
