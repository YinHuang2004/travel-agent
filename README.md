# 乐享旅途 TravelAgent —— 基于 RAG 与 Agent 的智能旅行规划系统

> 尚硅谷大模型项目实战《掌柜智库》旅游行业实战版。面向旅游场景（景点攻略 / 线路推荐 / 酒店信息 / 美食推荐 / 交通指南）的企业级 RAG 问答系统：**Milvus 混合检索（BGE-M3 稠密+稀疏）+ 多路召回 + RRF 融合 + 重排序 + 流式输出**。

## 一、项目概览

| 项 | 说明 |
|---|---|
| 行业题材 | 旅游（三亚 / 云南 / 厦门 / 张家界 / 成都 / 杭州 六大目的地 × 5 类内容，30 篇文档） |
| 核心架构 | LangGraph 工作流编排的双流水线：**知识库导入流水线** + **智能检索问答流水线** |
| LLM | 阿里百炼 qwen-flash（OpenAI 兼容协议，SSE 流式） |
| Embedding | **本地 BGE-M3**（pymilvus-model BGEM3EmbeddingFunction，稠密 1024 维 + 稀疏词项权重） |
| 向量库 | **Milvus 混合检索**（milvus-lite 内嵌引擎，hybrid_search + RRFRanker(k=60) 服务端融合；双集合 kb_chunks / kb_item_names，与原版完全对齐） |
| Rerank | **BAAI/bge-reranker-v2-m3**（SiliconFlow API，与原版同一模型） |
| 文档解析 | **MinerU API**（PDF → Markdown 结构化解析 + OCR；md 文档直读） |
| Web | FastAPI + SSE 流式输出 + 原生 JS 聊天前端 |
| 历史 | SQLite 会话历史（多轮对话 + 历史记录管理） |

## 二、架构

### 1. 知识库导入流水线（LangGraph 线性编排）

```
entry(任务分发: md直读 / pdf走MinerU解析) → split_recognize(语义切片+主体识别) → store(BGE-M3向量化+Milvus入库)
```

- **entry**：扫描 `data/docs/{分类目录}/`，按目录映射内容类型、按文件名预判目的地；`.pdf` 自动调 MinerU API 转 Markdown（对应原版"任务分发 + PDF结构化解析"节点）；
- **split_recognize**：按 Markdown 标题树语义切片（超长二次切分 + overlap 重叠 + 继承父标题）→ LLM 主体识别（city / category / item_name，失败降级为文件名规则）；
- **store**：本地 BGE-M3 编码稠密+稀疏向量 → Milvus 双集合入库（每条切片带 dense+sparse+标量元数据）。

### 2. 智能检索问答流水线（LangGraph 扇出/汇聚）

```
rewrite(意图改写+目的地提取, 多轮)
   → confirm(主体确认: item_name 混合检索, 确认/候选两级)
      → ① hybrid   Milvus 混合检索: BGE-M3 稠密路 + 稀疏路 → RRFRanker 服务端融合, city 过滤=范围检索
      → ② hyde     HyDE 假设性文档检索（LLM 写假设答案 → 再编码 → 混合检索）
      → ③ web      百炼 WebSearch MCP 联网搜索（第三路）
   → rrf(三路并行扇出/汇聚, 跨路 RRF 融合, 同源去重) → rerank(bge-reranker-v2-m3 精排 + 防断崖截断 Top-K) → build_context
   → Web 层 qwen-flash 流式生成 → SSE 逐字输出 + 引用来源
```

**防断崖截断**：Top 候选按 rerank 分数降序，分数跌破最高分 55% 的位置即"相关/无关分界线"，在此动态截断（K 不写死，由分数分布决定，限幅 [3, 6]）。

## 三、目录结构与文件职责

```
travel-agent/
├── .env                       # 全部密钥与配置（不入库）
├── pyproject.toml             # uv 依赖清单（清华镜像）
├── data/
│   ├── docs/                  # 旅游知识源文档（按分类目录组织）
│   ├── milvus_travel.db/      # Milvus 内嵌数据库（milvus-lite 持久化目录）
│   └── history.db             # 会话历史 SQLite
├── prompts/                   # 提示词模板（与代码解耦）
│   ├── meta_extract.txt       #   主体识别（city/category/item_name）
│   ├── query_rewrite.txt      #   多轮意图改写 + item_names 提取
│   ├── hyde.txt               #   HyDE 假设性答案生成
│   └── answer.txt             #   最终答案生成（带引用规则）
├── app/
│   ├── conf/settings.py       # 全局配置中心（.env 单一来源）
│   ├── core/
│   │   ├── logger.py          # loguru 日志（控制台+文件双输出）
│   │   └── llm_client.py      # qwen-flash 客户端（同步/流式/JSON 三模式，指数退避重试）
│   ├── clients/
│   │   ├── bge_m3_embed.py    # 本地 BGE-M3：稠密+稀疏向量编码（懒加载，文档/查询双模式）
│   │   ├── siliconflow_rerank.py # bge-reranker-v2-m3 API（失败降级返回原序，不阻断链路）
│   │   ├── vl_client.py       # qwen-vl-plus 多模态视觉理解（图片→语义描述）
│   │   ├── oss_store.py       # 阿里云 OSS 图片存储（node_md_img 上传替换本地路径）
│   │   └── milvus_store.py    # Milvus 封装：双集合建表、混合检索（RRF/加权归一化）、标量过滤
│   ├── utils/
│   │   ├── task_utils.py      # 导入任务状态追踪（线程安全）
│   │   ├── history_store.py   # SQLite 会话历史（多轮+列表+删除）
│   │   └── sse_utils.py       # SSE 事件封装（start/citations/token/done/error）
│   └── web/
│       ├── main.py            # FastAPI：导入/状态/问答SSE/会话管理
│       └── static/index.html  # 聊天前端（SSE 流式渲染 + 引用展示）
├── import_process/            # ── 导入流水线（LangGraph）──
│   ├── state.py               #   ImportState 定义
│   ├── graph.py               #   图编排 + run_import 入口
│   └── nodes/
│       ├── node_entry.py              # 任务分发（md 直读 / pdf → MinerU）
│       ├── node_pdf_to_md.py          # MinerU API：PDF 结构化解析 → Markdown
│       ├── node_md_img.py             # 图片语义化：VLM 描述 + OSS 上传替换本地路径
│       ├── node_document_split.py     # 标题树语义切片
│       ├── node_item_name_recognition.py # LLM 主体识别（含降级）
│       └── node_import_milvus.py      # BGE-M3 向量化 + Milvus 双集合入库
├── query_process/             # ── 检索问答流水线（LangGraph）──
│   ├── state.py               #   QueryState 定义
│   ├── graph.py               #   图编排（三路并行扇出/汇聚: hybrid‖hyde‖web）+ run_retrieval 入口
│   └── nodes/
│       ├── node_query_rewrite.py  # 多轮意图改写（LLM 失败时枚举规则兜底）
│       ├── node_item_confirm.py   # 主体确认（四级阈值+澄清追问，混合检索）
│       ├── node_recall.py         # 两路本地召回（Milvus 混合 / HyDE）
│       ├── node_web_search.py     # 第三路召回：百炼 WebSearch MCP 联网搜索
│       ├── node_rrf.py            # 跨路 RRF 融合（k=60，同源去重）
│       ├── node_rerank.py         # 精排 + 防断崖动态截断
│       └── node_answer.py         # 上下文组装 + 答案 Prompt 构建
└── scripts/
    ├── run_import.py          # 命令行导入
    └── chat_cli.py            # 命令行问答（联调）
```

## 四、启动

```bash
# 1. 安装依赖（uv，Python 3.11；首次会拉 torch + BGE-M3 模型 2.3GB，见 .env BGE_M3_PATH）
uv sync

# 2. 导入知识库（30 篇文档，BGE-M3 CPU 编码约 5~6 分钟，模型首次加载约 15s）
uv run python scripts/run_import.py

# 3. 启动 Web 服务
uvicorn app.web.main:app --host 0.0.0.0 --port 8200
# 浏览器打开 http://127.0.0.1:8200

# 4. 命令行联调（可选）
uv run python scripts/chat_cli.py "三亚有哪些必去景点？"
```

> 💡 **Windows 一键启动**：双击根目录 `启动服务.bat`，自动检查知识库→（未导入则先导入）→启动服务→打开浏览器。

> ⚠️ **milvus-lite 单进程限制**：内嵌 Milvus 数据库文件同一时刻只能被一个进程打开。启动 Web 服务后，请勿同时运行 `scripts/chat_cli.py` 联调（会报 `Open local milvus failed`）。联调 CLI 与 Web 服务二选一。

### 性能优化（响应速度）

- **启动预热**：服务启动时后台预加载 BGE-M3 模型（约 20s）+ 预热一次编码 + 预加载 Milvus 集合，把冷启动开销从首个请求移到启动阶段——首问即可秒级响应（否则首问要等 ~24s 模型加载）。
- **意图改写快速路径**：首轮对话且问题已含目的地关键词（如"三亚有哪些必去景点"）时，跳过 LLM 改写直接正则提取目的地，省一次 ~4s 的 LLM 调用；多轮指代消解仍走 LLM。
- 实测（预热后）：首问 ~6.4s、后续问题 ~5.7s、多轮指代 ~7.6s（均为含完整 SSE 流式生成的端到端耗时，剩余时间主要是 qwen-flash 生成答案本身）。

## 五、与原版掌柜智库的对照与差异说明（如实标注，含降级点）

> ⚠️ 以下是对照原始文档逐节点核实的**真实差异清单**。原版代码规模 5500+ 行（含多模态、澄清交互、MongoDB、MCP 联网），本项目为面向旅游场景的实战精简版，**核心检索链路同构，但存在明确的降级**，面试讲时如实说明，别说过头。

| # | 环节 | 原版掌柜智库 | 本项目 | 差异性质 |
|---|---|---|---|---|
| 1 | 文档解析 | MinerU 解析 PDF | MinerU **云端 API**（同引擎，上传→轮询→下载 zip） | ✅ 等价（同引擎不同部署） |
| 2 | 向量模型 | 本地 BGE-M3（稠密+稀疏） | **同** | ✅ 一致 |
| 3 | 向量库 | Milvus 服务器（Docker） | **Milvus 内嵌引擎 milvus-lite**（同 pymilvus API） | ⚠️ 降级（嵌入式，改 URI 可切回服务器版） |
| 4 | **多模态图片理解** | **node_md_img 节点**：VLM 对图做 OCR+语义理解转文本 + MinIO 存图 | **已还原**：qwen-vl-plus 语义化 + 阿里云 OSS 存图（复用 lingou 配置） | ✅ 已对齐（VLM 换 qwen-vl-plus、MinIO 换 OSS） |
| 5 | 主体识别 | LLM 提取 item_name（商品名） | LLM 提取 city/category/item_name（目的地） | ✅ 同构（字段语义从"商品"换成"目的地"） |
| 6 | **主体确认分级** | **四级阈值**（>0.95/0.8/0.6）+ **澄清追问中断** | **已还原**：四级阈值（按 BGE-M3 归一化相似度标定）+ 澄清追问短路 | ✅ 已对齐（阈值按旅游数据分布标定，机制一致） |
| 7 | 多路召回 | 混合向量 + HyDE + **MCP 联网搜索** | **已还原**：三路召回（Milvus 混合 + HyDE + 百炼 WebSearch MCP） | ✅ 已对齐（MCP 已激活） |
| 8 | 融合 | RRF (k=60) | RRF (k=60)：Milvus 服务端融合 + 跨召回路客户端融合 | ✅ 一致（两级 RRF） |
| 9 | **重排模型** | **BAAI/bge-reranker-large**（本地下载） | **bge-reranker-v2-m3**（SiliconFlow API） | ⚠️ 模型不同（v2-m3 更新，效果相近；换 API 免下载） |
| 10 | 大模型 | qwen-flash（百炼） | qwen-flash（百炼） | ✅ 一致 |
| 11 | 会话存储 | MongoDB | SQLite | ⚠️ 降级（单机场景够用，分布式需换回） |
| 12 | 输出 | SSE 流式 | SSE 流式 + 引用来源 | ✅ 一致（+增强） |

> **结论**：核心检索链路（BGE-M3 稠密+稀疏 → Milvus hybrid_search → RRF → rerank 精排 → 防断崖 → qwen 流式）与原版同构；此前 4 处降级中，**多模态图片理解、主体确认四级阈值+澄清追问、MCP 联网搜索 3 处已按第七节还原**，仅剩重排模型换用更新的 v2-m3（用户确认保留）。剩余基础设施级替换（milvus-lite 内嵌 / MinerU·Reranker API 化 / MongoDB→SQLite）为合理等价，均可切换。

## 六、质量设计（对应需求"质量要求"）

- **导入鲁棒性**：单文件解析/识别失败仅记录到任务 errors，不阻断整体导入；LLM 主体识别失败降级为文件名规则；MinerU 解析失败跳过该文件；
- **检索鲁棒性**：HyDE 路失败静默跳过；rerank 连续失败降级返回原序；意图改写失败回退原问题 + 目的地枚举规则提取；
- **可追溯**：每个答案带 citations（文件名/城市/类别/源路径），证据块带来源标注；
- **范围检索**：确认目的地后带 city 标量过滤（Milvus expr），避免跨目的地内容互相污染；
- **分层清晰**：clients（模型/存储访问）与 import_process / query_process（业务编排）与 web（接口）三层解耦。

## 七、扩展方向（对应需求"后续扩展"，也是对齐原版的补回清单）

> ✅ 已还原（本轮）：多模态图片理解、主体确认四级阈值+澄清追问、MCP 联网搜索三处已实现，见上文对照表。**联网搜索与 OSS 图片上传凭证均已填入 `.env` 并冒烟验证通过**，两路已真正激活。以下为可选升级项。

- **联网搜索路（已激活）**：`node_web_search.py` 已实现并验证，`.env` 的 `MCP_DASHSCOPE_BASE_URL` 已填百炼 WebSearch MCP 地址。⚠️ **踩坑**：openai-agents SDK 的 `MCPServerStreamableHttp` 底层 mcp 库会先发 `server/discover`（协议 2026-07-28），而百炼网关 BaiLianMcpServer 只支持到 2024-11-05，遇未知方法直接 500（空响应体），故该节点改用手写轻量 MCP 客户端（`initialize` → `tools/call`，锁定 2024-11-05 协议 + httpx 同步调用），稳定可控。
- **图片语义化激活（已激活）**：`node_md_img.py` 已实现并验证，`.env` 的 `OSS_*` 四件套（endpoint/accessKey/secret/bucket）已填 `oss-cn-beijing.aliyuncs.com`/`huangyin2004`；当前旅游数据无图，节点扫描为空自动跳过。
- **后台管理、知识库管理与增量更新（已完成）**：按文件 hash 识别新增/变更/缺失，支持租户内重建；
- **权限与多租户（已完成并启用）**：JWT、RBAC、会话/任务归属、SQLite 复合主键和 Milvus 强制 tenant 过滤；
- **行程规划 Agent（已完成）**：qwen-flash function calling + 调用预算、重复调用和无进展保护；
- MongoDB 换回（多实例/分布式会话历史）；切回 Milvus 服务器版：`MILVUS_DB_PATH` 改为 `http://<host>:19530` 即可。

## 八、升级版新增（2026-10-18：评估实验体系 + Agent 化 + 需求扩展 + Vue 前端）

### 8.1 评估与 A/B 实验体系（借鉴 promptfoo 设计思想自研）

- 评估集 `data/eval/eval_set.jsonl`（30 核心题五层覆盖：单轮/多轮指代/澄清/跨城市/知识库外）；
- 基线（judge=qwen-flash 每题 2 次均值，端到端关流式）：Recall@5=0.9167、引用准确率=0.6435、Faithfulness=0.7972、P50=6.41s；
- A/B 框架 `experiments/`（registry/runner/report：单变量/矩阵对比/回归门禁 5%）；
- 实验结论（真实数据）：① answer prompt 约束式优于自由式（自由式拒答 0.667→0，维持 v1）；② 防断崖阈值三档无显著差异（维持 0.55）；③ 改写窗口 6vs8：A/B 均 30 题完整（qwen3.7-plus 同模型）——消解正确率 1.0 持平、B 忠实度降 5.6% 触发门禁，**维持 6 条**；实验②C 已补跑完整 30 题（plus 口径参考），三组实验全部完成。
- 新模型基线 baseline_v2（qwen3.7-plus→当前 qwen-max，2026-10-19/20）：Faithfulness 0.975、拒答 1.0、Recall@5 0.9167（与 flash 一致）、引用准确率 0.6435，代价 P50 33.5s（慢 5 倍）——生成质量换时延。
- 复现：`uv run python scripts/run_eval.py --name baseline --repeat 3`。结果记录 Git commit、数据集/Prompt SHA256、模型、温度、环境和 95% 置信区间；Token 覆盖 rewrite/HyDE/answer/judge 并按用途拆分。

### 8.2 Agent 化（planner + function calling 循环 + 复核）

- `query_process/nodes/node_planner.py`：正则快速意图分类（规划/问答），qa 走原快路径零延迟；
- `tests/agent_verify.sh` 是单个完整规划任务的 9 项链路断言，不再表述成“9 个 Agent 任务成功”。多任务成功率使用 `data/eval/agent_eval_set.jsonl`（6 个完整规划 + 6 个缺槽澄清）和 `uv run python scripts/run_agent_eval.py --name baseline --repeat 3` 量化。
- 工具池：search_kb（复用检索链）/ web_search（手写 MCP）/ get_weather（**真实 Open-Meteo API**，5日预报无需key）/ plan_itinerary（结构化行程 JSON）；
- 每次运行使用请求级工具上下文，tenant/citations/evidence 不再是模块全局变量；并发 Agent 不会串请求或串租户。
- 规划前确定性检查出发地、目的地、日期、天数、成人/儿童/老人、总预算/币种；缺槽进入可恢复澄清，不再默认成都。
- 对代订、付款、退改等真实交易请求返回 `approval_required`，只提供候选方案和人工操作清单；信息咨询不误拦截，系统不会声称已完成外部交易。
- 普通 RAG 回答启用上下文字符预算和生成后证据守卫：无证据直接拒答，未被问题或证据支持的价格/时间/距离数字在展示前隐藏，引用来源由服务端按实际上下文重建。
- 请求 Trace 记录检索健康度、工具结果状态、生成守卫和降级原因；离线 bad case 自动归因到改写、召回、融合/重排、生成、引用、工具或规划阶段。
- 运行状态和检查点落 SQLite（`data/agent_runs.db`），SSE 实时发送轮次/工具进度和完整 Token 分类账；支持查询、继续和 `POST /api/agent/runs/{run_id}/cancel` 中途取消。
- 手写工具循环默认最多 4 轮、8 次工具调用；相同工具与参数最多执行 2 次，并检测连续相同结果。单工具默认 45 秒、单任务默认 180 秒，超限/重复/无进展/失败均显式记录并降级；相关参数可通过 `AGENT_MAX_ROUNDS`、`AGENT_MAX_TOOL_CALLS`、`AGENT_MAX_SAME_TOOL_CALLS`、`AGENT_MAX_NO_PROGRESS`、`AGENT_TOOL_TIMEOUT_SECONDS`、`AGENT_TIMEOUT_SECONDS` 调整。`node_review.py` 确定性检查天数、时间顺序、预算与证据覆盖，LLM 结合约束和证据复核，调用失败时 fail-closed。

### 8.3 需求扩展六项（尚硅谷需求说明第 6 节）

| 扩展 | 实现 | 开关/验收 |
|---|---|---|
| 管理页 + Vue 前端 | `app/web/frontend/`（Vue3+Vite，聊天/登录/管理三页），构建产物挂载 static/ | `npm run build`；管理闭环可用 |
| 增量更新 | file_hash(sha256) 登记表 + 增量扫描（新增/变更/缺失标记），变更替换幂等 | `/api/import {"rebuild":false}` |
| 权限与多租户 | JWT 双令牌（access 2h + refresh 7d 落库可吊销/旋转）、httpOnly Cookie + Bearer 兼容、CSRF Origin 校验、RBAC(admin/user)、tenant_id 行级隔离（Milvus expr + 会话/登记/任务过滤） | `AUTH_ENABLED=1`、`MULTI_TENANT_ENABLED=1`；8/8 Case 与真实 Milvus Lite 回归通过 |
| 行程规划 + 推荐 | Agent 规划 → `itinerary` SSE 事件 → 行程卡片；`GET /api/recommend` 规则型推荐（非协同过滤） | 规划类问题冒烟 |
| 视频检索 | srt/txt 时间轴切片（start/end/video_title/scenic_area），citations 扩展时间轴 | `VIDEO_RETRIEVAL_ENABLED=1` + `data/docs/video_samples/` 样例 |
| 多模态检索 | 图片→vl 描述+OSS URL 入库，命中返回 `image_citations` 事件 | `MULTIMODAL_ENABLED=1` + `data/docs/image_samples/` 样例（**真实照片**，来源 Unsplash，VL 模型 qwen3-vl-plus 描述带地点上下文） |

### 8.4 其他

- pytest：`uv run pytest tests/ -v`（真实图三路可达与 join、RRF、Agent 并发租户隔离、槽位、复核 fail-closed、运行状态权限、history 并发等）；
- Docker：`Dockerfile` + `docker-compose.yml`（uv 薄镜像，模型与数据 volume 外置）；
- 冒烟：`bash tests/smoke.sh`（鉴权 401/403/Cookie/CSRF/旋转吊销、增量幂等/变更/缺失/删除、视频/图片命中、Agent 降级、双租户隔离）；
- 新依赖：pyjwt / bcrypt（passlib 与 bcrypt5 不兼容弃用）/ pytest(dev) / milvus-lite / FlagEmbedding（显式声明，防 uv 重解析裁剪 extras）。

> ⚠️ 当前依赖口径：`pymilvus[model]>=3.0,<3.1`，并显式声明 `milvus-lite>=3.2.2` 与 `flagembedding>=1.4.2`；README 与 `pyproject.toml` 保持一致。
