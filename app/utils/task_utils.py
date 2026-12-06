# -*- coding: utf-8 -*-
"""导入任务管理：任务状态追踪（对应需求"导入过程支持任务状态追踪"）。"""
import threading
import time
import uuid
from typing import Dict, List, Optional

_tasks: Dict[str, Dict] = {}
_lock = threading.Lock()


class TaskAlreadyRunningError(RuntimeError):
    """同一租户已有导入任务运行时拒绝创建第二个任务。"""


def create_task(total_files: int, tenant_id: str = "default", user_id: str = "0",
                exclusive: bool = False) -> str:
    """建立带租户和所有者归属的内存导入任务并返回短 ID。"""
    task_id = f"import_{uuid.uuid4().hex[:8]}"
    with _lock:
        if exclusive and any(
            task.get("tenant_id") == tenant_id and task.get("status") == "running"
            for task in _tasks.values()
        ):
            raise TaskAlreadyRunningError(f"租户 {tenant_id} 已有导入任务运行中")
        _tasks[task_id] = {
            "task_id": task_id,
            "tenant_id": tenant_id,
            "user_id": str(user_id),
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
    """原子合并任务字段；未知任务静默忽略以容忍后台线程晚到更新。"""
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task.update(kwargs)


def mark_file_done(task_id: str, file_name: str, chunks: int) -> None:
    """记录单文件成功及新增切片数，不改变任务最终状态。"""
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task["processed"] += 1
        task["current_file"] = file_name
        task["chunks"] += chunks


def mark_file_error(task_id: str, file_name: str, err: str) -> None:
    """记录截断后的单文件错误，允许批量导入继续处理其余文件。"""
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task["errors"].append({"file": file_name, "error": str(err)[:200]})


def finish_task(task_id: str, status: str) -> None:
    """写入任务终态与完成时间。"""
    with _lock:
        task = _tasks.get(task_id)
        if task is None:
            return
        task["status"] = status
        task["finished_at"] = time.time()


def get_task(task_id: str, tenant_id: str = "", user_id: str = "") -> Optional[Dict]:
    """返回任务快照；提供租户或用户时必须同时满足归属条件。"""
    with _lock:
        task = _tasks.get(task_id)
        if task and tenant_id and task.get("tenant_id") != tenant_id:
            return None
        if task and user_id and task.get("user_id") != str(user_id):
            return None
        return dict(task) if task else None


def list_tasks(tenant_id: str = "", user_id: str = "") -> List[Dict]:
    """按租户和所有者列出任务；空条件仅供进程内诊断。"""
    with _lock:
        return [
            dict(task) for task in _tasks.values()
            if (not tenant_id or task.get("tenant_id") == tenant_id)
            and (not user_id or task.get("user_id") == str(user_id))
        ]
