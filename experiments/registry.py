# -*- coding: utf-8 -*-
"""实验注册表：实验名 → 变体定义（单变量原则，一次只改一个参数）。

设计对标 promptfoo：声明式变体注册 + 矩阵对比 + 回归门禁。
变体配置字段（与 run_eval.py 的覆盖机制一一对应）：
- answer_prompt : 覆盖 answer prompt 文件路径（实验①）
- cliff         : 覆盖 settings.RERANK_DROP_THRESHOLD（实验②）
- rewrite_limit : 覆盖 settings.REWRITE_HISTORY_LIMIT（实验③）
"""
EXPERIMENTS: dict = {
    "answer_prompt": {
        "title": "实验① answer prompt 措辞：约束式（现状 v1） vs 自由式（v2）",
        "primary": ["citation_precision", "faithfulness"],   # 主指标（先定后跑，禁止事后挑）
        "variants": {
            "A": {"answer_prompt": "prompts/answer_v1.txt"},
            "B": {"answer_prompt": "prompts/answer_v2.txt"},
        },
    },
    "cliff_threshold": {
        "title": "实验② 防断崖阈值 RERANK_DROP_THRESHOLD：0.55（现状） / 0.50 / 0.60 三档",
        "primary": ["citation_precision"],
        "variants": {
            "A": {"cliff": 0.55},
            "B": {"cliff": 0.50},   # 预期副作用：更多噪声 chunk 进入上下文
            "C": {"cliff": 0.60},
        },
    },
    "rewrite_window": {
        "title": "实验③ 改写历史窗口 REWRITE_HISTORY_LIMIT：6（现状） vs 8",
        "primary": ["rewrite_acc", "total_tokens"],
        "variants": {
            "A": {"rewrite_limit": 6},
            "B": {"rewrite_limit": 8},
        },
    },
}
