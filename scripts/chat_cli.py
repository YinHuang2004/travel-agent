# -*- coding: utf-8 -*-
"""命令行问答（联调用）：python scripts/chat_cli.py "三亚有哪些必去景点" """
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.llm_client import chat  # noqa: E402
from query_process.graph import run_retrieval  # noqa: E402
from query_process.nodes.node_answer import build_answer_messages  # noqa: E402

if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else "三亚有哪些必去景点？"
    state = run_retrieval(q, session_id="cli")
    print("=" * 60)
    print(f"改写后问题：{state.get('rewritten_query')}")
    print(f"确认目的地：{state.get('confirmed_cities')} / 候选：{state.get('candidate_cities')}")
    # 澄清追问短路：直接打印反问话术
    if state.get("clarify_question"):
        print(f"澄清追问：{state['clarify_question']}")
        sys.exit(0)
    print(f"证据块：{len(state.get('context', []))} 个")
    for c in state.get("context", []):
        m = c["metadata"]
        print(f"  - [{m.get('file_title')}|{m.get('city')}] rerank={c['rerank_score']:.3f} routes={c['routes']}")
    print(f"引用来源：{[x['file_title'] for x in state.get('citations', [])]}")
    print("=" * 60)
    messages = build_answer_messages(q, state.get("context", []), [])
    print(chat(messages))
