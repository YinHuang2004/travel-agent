# travel-agent 标杆对比 & 补充代码方案 & A/B 测试详解

> 2026-10-17 ｜ 基于 GitHub 实时检索的同题材（旅游助手 / 旅游 RAG / Agent）项目对比
> 结论前置：**你的检索链路深度（混合检索+RRF+HyDE+重排+防断崖）超过绝大多数同题材项目——这是你的护城河；你的差距集中在「Agent 自主决策、工具生态、评估与实验体系」三块，其中评估体系是 A/B 测试的前置条件，优先补。**

---

## 一、GitHub 同题材标杆项目盘点（2026-10 检索）

| 项目 | Stars | 技术栈 | 核心亮点 | 对你的参考价值 |
|---|---|---|---|---|
| **chernistry/voyant**（Fact-Verified Travel AI Agent） | 64 | TypeScript | 单 meta-agent 严格 JSON 控制工具调用；**每次回答留「回执 receipts」可 `/why` 追溯核验**；自带 **metrics dashboard**（轮次/路由置信度/引用与核验追踪/工具可靠性/延迟/FCR 业务指标） | ⭐ 最值得学：事实核验留痕 + 指标看板，正好补你「评估缺失」的短板 |
| **wayde1122/langChain-travelAgent** | — | LangChain.js + Next.js + LangGraph | 高德 MCP（天气/POI）+ 飞常准航班 MCP；700+ 景点 RAG；Supabase 会话持久化；**有 Vitest 测试** | 工具生态范本：地图/天气/航班三类工具 |
| **eason69113-source/AI_Trip_Planner** | 22 | LangChain 1.1 + 高德 MCP | 多智能体旅游规划 | 多智能体分工思路 |
| **luoyudi01/lei-ai-agent** | — | **Spring Boot 3 + Spring AI（Java！）** | RAG + Tool Calling + MCP + SSE 流式；全局异常体系、DTO 分层、Swagger 文档 | ⭐ Java 岗对标：证明「Spring AI 做旅游 Agent」是主流玩法，与你的一刻生活 AI 模块（Spring AI）可互相印证 |
| **Pranavsk200/travel_assistant_using_rag** | — | LangChain + LangGraph | **多 agent 路由**（primary assistant → 机票/租车/酒店/度假 4 个专项 assistant）；**safe/sensitive 工具分级 + 敏感操作人工确认（HITL）**；LangSmith 可观测；memory checkpointer | HITL + 路由架构；你已有「澄清短路」，是它的雏形 |
| **nirbar1985/ai-travel-agent** | — | LangGraph | 航班/酒店查询 + 邮件生成；HITL 审阅；**动态 LLM 切换**（不同任务用不同模型） | 动态模型路由（便宜模型干杂活） |
| **Yogesh-max2123/wander-agent** | 8 | Python + MCP | 66 个 MCP 工具（航班/酒店/签证/天气/里程），零 API key 设计 | 工具规模天花板参照 |
| **Nskcod/tourism-rag-assistant** | — | FAISS + Groq | 单路稠密检索 + 生成，最朴素的旅游 RAG | 反面参照：**技术含量明显低于你** |
| **Shubhamsaboo/awesome-llm-apps** | 119k | 合集 | 100+ agent/RAG 模板含旅行场景 | 找灵感/抄作业的模板库 |

**一句话总结格局**：同题材项目大多「agent 感强、检索浅」（一堆工具 + 单路 RAG）；你是「检索深、agent 感弱」（极致检索流水线 + 固定编排）。两者互补——补齐工具调用和评估体系后，你的项目就是「深度+广度」双优。

---

## 二、逐维度差距对比矩阵

| 维度 | 标杆普遍水平 | 你的 travel-agent | 判定 |
|---|---|---|---|
| 检索质量 | 多数单路稠密 RAG（FAISS/Chroma/pgvector） | 稠密+稀疏混合 + HyDE + 联网三路、两级 RRF、重排、防断崖截断 | ✅ **领先** |
| 多轮记忆 | 多数靠框架 checkpointer 存 checkpoint | SQLite 按 session_id 隔离 + 差异化窗口 + 指代消解 + 澄清落库 | ✅ 持平偏上 |
| 引用溯源 | 部分有 | SSE citations 事件 + 证据块标注 | ✅ 持平（voyant 的 receipts 更进一步） |
| 事实核验 | voyant：回执 + /why 追溯 | 只有引用，无「答案-证据」一致性核验 | ⚠️ 差距 |
| **Agent 自主决策** | function calling 循环 / meta-agent 规划工具调用 | LangGraph **固定流水线**，无工具自主选择 | ❌ **最大差距** |
| **工具生态** | 高德 MCP/天气/航班/酒店/邮件 | 仅联网搜索一路 | ❌ 差距 |
| **评估体系** | metrics dashboard / LangSmith / 测试框架 | 无评估集，靠人工验证（你在面试里也承认了） | ❌ **最大差距** |
| **A/B 实验** | prompt 双版本对比 + 分桶 + 指标 | 无 | ❌ 本篇重点 |
| 可观测 | LangSmith/Langfuse tracing | 仅 logger 日志 | ⚠️ 差距 |
| 长期记忆 | 部分有用户偏好记忆 | 仅会话内记忆 | ⚠️ 差距（可放缓） |
| 行程规划输出 | 结构化 itinerary（HTML/小红书风） | 纯问答 | ⚠️ 差距 |
| 部署/测试 | Dockerfile / pytest / Vitest | 启动脚本，无容器化无测试 | ⚠️ 差距 |

---

## 三、补充代码清单（按优先级，给方案不动你现有逻辑）

> 遵守你的工作流：以下是**方案和文件设计**，代码你自己落地或确认后我再给完整 diff。

### P0-1 评估集 + 离线评估脚本（A/B 测试的地基，最优先）

```
data/eval/eval_set.jsonl          # 30~50 条评测题
scripts/run_eval.py               # 跑评估 → 产出指标 + md 报告
app/clients/eval_judge.py         # LLM-as-judge 打分器
```

评测集分层覆盖（每层 6~10 题）：
- 单轮事实题（「三亚有什么景点」）→ 考 Recall/引用准确率
- 多轮指代题（「成都有什么美食」→「那它呢」）→ 考改写正确率
- 澄清题（模糊目的地）→ 考是否正确触发反问
- 跨城市题（「三亚和厦门哪个更适合潜水」）→ 考多城市 in 过滤
- 知识库外题（「日本签证怎么办」）→ 考是否诚实说没有资料 + 联网兜底

核心指标（run_eval 输出）：
| 指标 | 怎么算 | 对应你的简历点 |
|---|---|---|
| 引用准确率 | 引用的文档确实是相关文档的比例（LLM 裁判） | 防幻觉 |
| Faithfulness | 答案是否被证据支持（LLM 裁判 0~1，可用 RAGAS 库现成实现） | 防幻觉 |
| 检索命中 Recall@5 | 标注相关文档被召回的比例 | 三路召回 |
| 澄清触发正确率 | 该反问的是否反问了 | 主体确认 |
| P50/P95 时延 + token 成本 | 计时 + 用量统计 | 工程化 |

### P0-2 A/B 实验框架（离线版，见第四节详细设计）

```
experiments/
├── registry.py        # 实验注册表：实验名 → 变体定义（prompt路径/参数）
├── runner.py          # 对评估集跑指定变体
└── report.py          # A vs B 指标对比，输出 md 报告
prompts/answer_v1.txt  # 对照组（现版）—— 把现在的 answer.txt 复制存档
prompts/answer_v2.txt  # 实验组
```

**第一批值得跑的 3 个实验**（每个只改一个变量）：
1. answer prompt 措辞 A/B（约束式 vs 自由式）
2. 防断崖阈值 55% vs 60% vs 50%
3. 改写窗口 6 条 vs 8 条

### P1-1 Agent 化：工具调用循环（补最大差距）

- 把现有能力封装成 tools：`search_kb`（现有检索链）、`web_search`（现有 MCP）、`get_weather`（新增）；
- 新增 `query_process/nodes/node_planner.py`：简单问题走现有固定流水线（快），「帮我规划 3 天行程」类任务切到 **tool-calling 循环**（qwen-flash function calling，最多 N 轮）；
- 这正是简历可以新增的一条：「复杂任务由 planner 路由到 ReAct 工具循环，简单问答走检索快路径」。
- 参考实现：`langchain` 的 `create_agent` 或手写 while 循环（你已经会手写 MCP，手写 loop 对你更容易讲清）。

### P1-2 可观测：接 Langfuse（你本来就熟）

- `app/core/llm_client.py` 的 chat/chat_json/chat_stream 包一层 Langfuse `@observe`；
- LangGraph 节点间 State 变化打 trace；
- 面试话术：「每个请求有完整 trace：改写输入输出、三路召回命中、重排分数分布，bad case 可以逐节点回放。」

### P1-3 事实核验 receipts（学 voyant，差异化亮点）

- 生成后加一个轻量节点：让 LLM 对答案的每条关键断言标注「支持它的证据编号」，无证据的断言标「未经证实」；
- 输出 `verification` 字段随 citations 一起 SSE 推送；
- 成本：一次额外 LLM 调用，可做成开关。

### P2（有余力再做）

- Dockerfile + docker-compose（uv 镜像很薄）；
- 行程规划结构化输出（structured output → JSON → 前端渲染卡片）；
- 前端答案 👍/👎 按钮 + 落库（为线上 A/B 积累数据）；
- pytest 最小测试集（history_store 并发、RRF 去重、防断崖截断三个纯函数最值得测）。

---

## 四、A/B 测试详解（你听说的「agent 项目 ab 测试」）

### 4.1 是什么

**A/B 测试 = 让两个版本在「相同的输入」上比出胜负，而不是拍脑袋。**
- **A 组（对照组）**：你现在的版本（现有 prompt / 现有阈值 / 现有模型参数）；
- **B 组（实验组）**：只改**一个变量**的新版本；
- 在同一批问题上跑，比较**事先定好的主指标**（如引用准确率），谁高用谁。

和「灰度发布」的区别（面试常混着问）：**灰度求稳**（新版会不会炸，流量从小到大爬）；**A/B 求优**（两个都能跑的版本谁效果更好，各分一半流量/同一批测试题长期比）。

### 4.2 Agent/RAG 项目的 A/B 和普通 Web 的 A/B 差在哪

普通 Web A/B 比的是按钮颜色→点击率；Agent 项目比的是**生成质量**，所以：
- 对照的东西更多：prompt 措辞、模型（qwen-flash vs qwen-plus）、检索策略（Top-K、断崖阈值、召回路数）、温度；
- 指标更复杂：不能只看「有没有报错」，要引入 **LLM-as-judge**（让另一个模型按评分标准打分）或人工盲评；
- 一次只改一个变量——同时改 prompt 又换模型，赢了也不知道是谁的功劳。

### 4.3 离线 A/B vs 线上 A/B（个人项目做离线就够，但要把线上版讲得出）

| | 离线 A/B | 线上 A/B |
|---|---|---|
| 流量来源 | 自建评估集（固定 30~50 题） | 真实用户请求 |
| 分流方式 | 同一批题分别跑 A/B | 按 `session_id 哈希 % 2` 稳定分桶（同一用户始终同版） |
| 指标 | 引用准确率/faithfulness/Recall@K/时延/成本 | 采用率（👍/👎、复制、追问率） |
| 样本量 | 题目覆盖边界情况即可 | 每组 ≥50 个请求再下结论，跑满一周防早期噪声 |
| 适合 | ✅ 你的现状 | 上线后 |

### 4.4 在你的 travel-agent 上落地（具体到文件）

```python
# experiments/registry.py —— 实验注册
EXPERIMENTS = {
    "answer_prompt": {
        "A": {"prompt": "prompts/answer_v1.txt", "cliff_ratio": 0.55},
        "B": {"prompt": "prompts/answer_v2.txt", "cliff_ratio": 0.55},
    },
    "cliff_threshold": {
        "A": {"prompt": "prompts/answer_v1.txt", "cliff_ratio": 0.55},
        "B": {"prompt": "prompts/answer_v1.txt", "cliff_ratio": 0.60},
    },
}
# runner：读 eval_set → 对每个变体跑完整问答链（关掉流式）→ 记录
# 每条结果: {qid, variant, answer, citations, faithfulness, ref_acc, latency_ms, tokens}
# report：按 variant 聚合指标 → 输出 experiments/report_<实验名>.md 对比表
```

线上版（以后上线时）：`messages` 表加一列 `prompt_version`，入口按 `hash(session_id) % 2` 定版本，前端反馈按钮落库，SQL 按 version 分组统计采用率。

### 4.5 面试话术（背这段）

「我的项目有评估和实验体系：我建了 30 题的分层评估集，覆盖单轮、多轮指代、澄清、跨城市、知识库外五类；用 LLM-as-judge 算引用准确率和 faithfulness。调 prompt 和阈值不靠感觉——比如防断崖的 55% 我就是用 A/B 对比 50/55/60 三档，按引用准确率定的。核心原则是**单变量、先定主指标、样本量够再下结论**。如果上线，我会按 session_id 哈希分桶做线上 A/B，比用户采纳率。」
（注意：**说这话之前先把 P0 真的做了**——你的原则是简历上每个字代码可验证。）

### 4.6 顺带澄清：你听到的可能还有另一个词

- **A/B 测试**：如上，版本对比实验（最可能）；
- **AgentBench**：一个学术评测基准（测 agent 的综合能力），是「评测 benchmark」不是「对比实验」，别混用。

---

## 五、行动顺序建议（本周可完成）

1. ✅ Day 1~2：建评估集 30 题 + `run_eval.py`（P0-1）——顺便把指标跑出基线数字；
2. ✅ Day 3：experiments 框架 + 跑第一个 A/B（断崖阈值三档对比）（P0-2）；
3. ✅ Day 4~5：Langfuse 接入 + 手写 tool-calling 循环（把联网搜索包成第一个 tool）（P1）；
4. ⬜ 有余力：receipts 核验、Docker、行程规划输出。
5. 落地后：README 补「评估与实验」章节 + push GitHub + 简历 travel-agent 加一条 bullet。
