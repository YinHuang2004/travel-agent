# -*- coding: utf-8 -*-
"""最小测试集（P2 加分项）：只测三个纯逻辑——RRF 去重融合 / 防断崖截断 / history 并发写。

运行：uv run pytest tests/ -v
说明：防断崖测试通过 monkeypatch 打桩 SiliconFlow rerank API（离线、不调外部服务）。
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest


# ==================== 1. RRF 去重融合 ====================

def test_rrf_fusion_dedup_and_merge():
    """三路召回含同源 chunk：去重合并、多路加权、保留最优原文。"""
    from query_process.nodes.node_rrf import rrf_fusion

    state = {
        "dense_hits": [
            {"id": "a", "content": "A-dense", "score": 0.9, "metadata": {}},
            {"id": "b", "content": "B", "score": 0.8, "metadata": {}},
        ],
        "hyde_hits": [
            {"id": "a", "content": "A-hyde", "score": 0.7, "metadata": {}},
            {"id": "c", "content": "C", "score": 0.6, "metadata": {}},
        ],
        "web_hits": [
            {"id": "a", "content": "A-web", "score": 0.5, "metadata": {}},
        ],
    }
    out = rrf_fusion(state)
    fused = {f["id"]: f for f in out["fused"]}

    # a 被三路命中：融合分 = 1/(60+1)*3
    assert fused["a"]["routes"] == 3
    assert abs(fused["a"]["rrf_score"] - 3 / 61) < 1e-9
    # b/c 单路命中
    assert fused["b"]["routes"] == 1
    # 同源去重：a 的原文保留 dense 路（分数最高）的版本
    assert fused["a"]["content"] == "A-dense"
    # a 排第一（三路共识）
    assert out["fused"][0]["id"] == "a"
    # 总数去重后 = 3 个不同 chunk
    assert len(out["fused"]) == 3


# ==================== 2. 防断崖动态截断 ====================

@pytest.fixture()
def patched_rerank(monkeypatch):
    """打桩 SiliconFlow rerank：按传入文本顺序返回预设分数（离线）。"""
    scores_holder = {}

    def fake_rerank(query, texts, top_n=30):
        scores_holder["scores"] = scores_holder.get("scores", [1.0, 0.9, 0.5, 0.2])
        return [{"index": i, "relevance_score": s} for i, s in enumerate(scores_holder["scores"])]

    from app.clients import siliconflow_rerank
    monkeypatch.setattr(siliconflow_rerank, "rerank", fake_rerank)
    monkeypatch.setattr("query_process.nodes.node_rerank.rerank", fake_rerank)
    return scores_holder


def _mk_state(scores):
    """构造 fused 状态：每个分数对应一个候选。"""
    return {"rewritten_query": "测试", "fused": [
        {"id": f"c{i}", "content": f"chunk{i}", "metadata": {"file_title": f"f{i}.md"},
         "routes": 1, "score": s}
        for i, s in enumerate(scores)
    ]}


def test_cliff_truncation_cuts_at_cliff(patched_rerank):
    """分数 [1.0,0.9,0.5,0.2]，阈值 0.55：断崖位=2 → 截断 2 篇，限幅下限 3 → 取 3。"""
    from query_process.nodes.node_rerank import rerank_nodes
    patched_rerank["scores"] = [1.0, 0.9, 0.5, 0.2]
    out = rerank_nodes(_mk_state([1.0, 0.9, 0.5, 0.2]))
    # cut=2（0.5 < 1.0*0.55），k = max(3, min(2, 6)) = 3
    assert len(out["context"]) == 3
    assert out["context"][0]["rerank_score"] == 1.0


def test_cliff_truncation_all_relevant_hits_max(patched_rerank):
    """全部高相关（断崖位=len）：不丢召回，候选只有 4 → 取 4。"""
    from query_process.nodes.node_rerank import rerank_nodes
    scores = [1.0, 0.95, 0.9, 0.85]
    patched_rerank["scores"] = scores
    out = rerank_nodes(_mk_state(scores))
    assert len(out["context"]) == 4  # 全相关时不丢召回


def test_cliff_truncation_all_irrelevant_hits_min(patched_rerank):
    """分数都很低：断崖位=0 理论上全截，但下限 3 兜底（联网路通常补信息）。"""
    from query_process.nodes.node_rerank import rerank_nodes
    scores = [0.2, 0.1, 0.05, 0.01]
    patched_rerank["scores"] = scores
    out = rerank_nodes(_mk_state(scores))
    assert len(out["context"]) == 3


# ==================== 3. history 并发写（单连接 + threading.Lock） ====================

def test_history_concurrent_writes(tmp_path, monkeypatch):
    """8 线程并发写 + 读：全局锁串行化，无丢失、无异常（多线程安全的核心验证）。"""
    from app.conf.settings import settings  # 注意：这里要的是 Settings 实例，不是 app.conf.settings 模块
    db_path = str(tmp_path / "history_test.db")
    monkeypatch.setattr(settings, "HISTORY_DB_PATH", db_path)

    # 重新加载模块以使用测试库路径
    import importlib
    from app.utils import history_store
    importlib.reload(history_store)

    errors = []

    def worker(tid):
        try:
            for i in range(5):
                history_store.add_message(f"s{tid}", "user", f"msg-{tid}-{i}")
                history_store.get_history(f"s{tid}")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发写出现异常：{errors[:3]}"
    # 每线程 5 条 × 8 线程 = 40 条，无丢失
    total = history_store._get_conn().execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    assert total == 40
