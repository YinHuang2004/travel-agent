# -*- coding: utf-8 -*-
"""导入流水线状态定义（LangGraph State）。"""
from typing import Annotated, List, TypedDict


def merge_list(old: list, new: list) -> list:
    """Reducer：列表追加合并。"""
    return old + new


class ImportState(TypedDict, total=False):
    docs: Annotated[List[dict], merge_list]        # [{path, file_title, category_dir, city_guess, content}]
    chunks: Annotated[List[dict], merge_list]      # 切片
    item_names: Annotated[List[dict], merge_list]  # 主体名条目
    total_files: int
    failed_files: List[dict]                       # [{file, error}]
    # ---- 升级新增（5.5-2/3 增量与租户）----
    tenant_id: str                                 # 导入目标租户（default = 升级前行为）
    only_paths: List[str]                          # 增量导入：仅加载这些路径（新增/变更文件）
    replace_titles: List[str]                      # 增量替换：入库前先删除这些文档的旧切片
