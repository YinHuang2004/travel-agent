# -*- coding: utf-8 -*-
"""全局配置：从 .env 读取，统一收敛到 Settings，避免散落各处。"""
import os

from dotenv import load_dotenv
from loguru import logger

# 项目根目录 = app/conf/ 的上两级
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
load_dotenv(os.path.join(BASE_DIR, ".env"))


class Settings:
    """项目配置中心（.env 单一来源）"""

    # ---- 阿里云百炼 DashScope ----
    DASHSCOPE_API_KEY: str = os.getenv("DASHSCOPE_API_KEY", "")
    DASHSCOPE_BASE: str = os.getenv("DASHSCOPE_BASE", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    DASHSCOPE_NATIVE_BASE: str = os.getenv("DASHSCOPE_NATIVE_BASE", "https://dashscope.aliyuncs.com/api/v1")

    # ---- 模型 ----
    LLM_MODEL: str = os.getenv("LLM_MODEL", "qwen-flash")
    VL_MODEL: str = os.getenv("VL_MODEL", "qwen-vl-plus")   # 多模态图片理解（node_md_img）
    EMBED_MODEL: str = os.getenv("EMBED_MODEL", "text-embedding-v4")
    EMBEDDING_DIM: int = int(os.getenv("EMBEDDING_DIM", "1024"))
    RERANK_MODEL: str = os.getenv("RERANK_MODEL", "gte-rerank-v2")
    LLM_TEMPERATURE: float = float(os.getenv("LLM_TEMPERATURE", "0.3"))

    # ---- 可选：SiliconFlow（bge-reranker-v2-m3 API，与原版重排模型一致）----
    SILICONFLOW_API_KEY: str = os.getenv("SILICONFLOW_API_KEY", "")
    SILICONFLOW_BASE: str = os.getenv("SILICONFLOW_BASE", "https://api.siliconflow.cn/v1")

    # ---- 本地 BGE-M3（稠密+稀疏向量，与原版掌柜智库一致）----
    BGE_M3_PATH: str = os.getenv("BGE_M3_PATH", "D:/ai_models/bge-m3")
    BGE_DEVICE: str = os.getenv("BGE_DEVICE", "cpu")
    BGE_FP16: bool = os.getenv("BGE_FP16", "0") == "1"

    # ---- MinerU（PDF 结构化解析）----
    MINERU_API_KEY: str = os.getenv("MINERU_API_KEY", "")
    MINERU_BASE: str = os.getenv("MINERU_BASE", "https://mineru.net/api/v4")

    # ---- 阿里云 OSS（图片存储，node_md_img 上传替换本地路径用）----
    OSS_ENDPOINT: str = os.getenv("OSS_ENDPOINT", "")          # 如 oss-cn-hangzhou.aliyuncs.com
    OSS_ACCESS_KEY_ID: str = os.getenv("OSS_ACCESS_KEY_ID", "")
    OSS_ACCESS_KEY_SECRET: str = os.getenv("OSS_ACCESS_KEY_SECRET", "")
    OSS_BUCKET: str = os.getenv("OSS_BUCKET", "")              # 如 hmdp-images
    OSS_IMG_DIR: str = os.getenv("OSS_IMG_DIR", "travel-rag-images")  # 桶内图片目录前缀
    OSS_PUBLIC_BASE: str = os.getenv("OSS_PUBLIC_BASE", "")    # 公网访问前缀（如 https://hmdp-images.oss-cn-hangzhou.aliyuncs.com）

    # ---- 百炼 WebSearch MCP（联网搜索路，对齐原版 node_web_search_mcp）----
    MCP_DASHSCOPE_BASE_URL: str = os.getenv("MCP_DASHSCOPE_BASE_URL", "")   # Streamable HTTP 地址

    # ---- Milvus（本地内嵌引擎 milvus-lite，API 与服务器版一致）----
    MILVUS_DB_PATH: str = os.path.join(BASE_DIR, os.getenv("MILVUS_DB_PATH", "./data/milvus_travel.db").lstrip("./"))

    # ---- 可选：博查联网搜索 ----
    BOCHA_API_KEY: str = os.getenv("BOCHA_API_KEY", "")

    # ---- 存储 ----
    CHROMA_DIR: str = os.path.join(BASE_DIR, os.getenv("CHROMA_DIR", "./data/chroma").lstrip("./"))
    BM25_INDEX_PATH: str = os.path.join(BASE_DIR, os.getenv("BM25_INDEX_PATH", "./data/bm25/index.pkl").lstrip("./"))
    DOCS_DIR: str = os.path.join(BASE_DIR, os.getenv("DOCS_DIR", "./data/docs").lstrip("./"))
    HISTORY_DB_PATH: str = os.path.join(BASE_DIR, os.getenv("HISTORY_DB_PATH", "./data/history.db").lstrip("./"))

    # ---- 集合名 ----
    CHUNKS_COLLECTION: str = os.getenv("CHUNKS_COLLECTION", "kb_chunks")
    ITEM_NAME_COLLECTION: str = os.getenv("ITEM_NAME_COLLECTION", "kb_item_names")

    # ---- 切片参数 ----
    CHUNK_SIZE: int = 500          # 单片目标字符数
    CHUNK_OVERLAP: int = 80        # 重叠区域，保证上下文连续
    MIN_CHUNK_LEN: int = 30        # 短于此的碎片直接丢弃

    # ---- 知识库目的地枚举（意图改写降级提取用）----
    DESTINATIONS: list = ["三亚", "云南", "厦门", "张家界", "成都", "杭州"]

    # ---- 检索参数 ----
    RECALL_TOP_K: int = 20         # 每路召回条数
    RRF_K: int = 60                # RRF 融合常数
    RERANK_CANDIDATES: int = 30    # 送入重排的候选上限
    RERANK_DROP_THRESHOLD: float = 0.55  # 防断崖：低于最高分该比例的直接过滤
    RERANK_TOP_K_MIN: int = 3
    RERANK_TOP_K_MAX: int = 6
    HYDE_ENABLED: bool = True
    WEB_SEARCH_ENABLED: bool = True      # 有 MCP_DASHSCOPE_BASE_URL 才真正启用
    IMG_PROCESS_ENABLED: bool = True     # node_md_img 图片语义化（有 OSS 凭证才真正启用）

    # 改写历史窗口是成本与指代消解质量之间的可评测参数。
    REWRITE_HISTORY_LIMIT: int = int(os.getenv("REWRITE_HISTORY_LIMIT", "6"))

    # ---- 回答上下文与生成后守卫 ----
    ANSWER_CONTEXT_MAX_CHARS: int = int(os.getenv("ANSWER_CONTEXT_MAX_CHARS", "8000"))
    ANSWER_HISTORY_MAX_MESSAGES: int = int(os.getenv("ANSWER_HISTORY_MAX_MESSAGES", "4"))
    ANSWER_HISTORY_MAX_CHARS: int = int(os.getenv("ANSWER_HISTORY_MAX_CHARS", "2400"))
    ANSWER_GUARD_ENABLED: bool = os.getenv("ANSWER_GUARD_ENABLED", "1") == "1"

    # Agent 循环、复核、恢复和总超时。
    AGENT_ENABLED: bool = os.getenv("AGENT_ENABLED", "1") == "1"       # 总开关（关闭=纯固定流水线）
    AGENT_MAX_ROUNDS: int = int(os.getenv("AGENT_MAX_ROUNDS", "6"))    # function calling 最大轮数
    AGENT_MAX_TOOL_CALLS: int = int(os.getenv("AGENT_MAX_TOOL_CALLS", "12"))  # 单次任务工具调用总预算
    AGENT_MAX_SAME_TOOL_CALLS: int = int(os.getenv("AGENT_MAX_SAME_TOOL_CALLS", "2"))  # 相同工具+参数上限
    AGENT_MAX_NO_PROGRESS: int = int(os.getenv("AGENT_MAX_NO_PROGRESS", "2"))  # 连续相同结果上限
    AGENT_TOOL_TIMEOUT_SECONDS: int = int(os.getenv("AGENT_TOOL_TIMEOUT_SECONDS", "120"))  # 单工具超时（plan_itinerary 合成完整行程 JSON 需要大余量）
    AGENT_TOOL_POOL_WORKERS: int = int(os.getenv("AGENT_TOOL_POOL_WORKERS", "4"))  # 复用工具线程池大小，多会话并发时生效
    AGENT_TOOL_MAX_OUTPUT_CHARS: int = int(os.getenv("AGENT_TOOL_MAX_OUTPUT_CHARS", "12000"))
    AGENT_REVIEW_ENABLED: bool = os.getenv("AGENT_REVIEW_ENABLED", "1") == "1"  # 规划结果复核
    AGENT_DRAFT_REVIEW_ENABLED: bool = os.getenv("AGENT_DRAFT_REVIEW_ENABLED", "0") == "1"  # 草案模式是否走完整复核（默认关：草案定位为快速预览，复核重算约 1 分钟且常因缺槽位误报）
    AGENT_DRAFT_ENABLED: bool = os.getenv("AGENT_DRAFT_ENABLED", "1") == "1"    # 目的地明确但缺槽位时先出草案行程再追问（关闭=探索模式）
    AGENT_MODEL: str = os.getenv("AGENT_MODEL", "")                    # 空 = 沿用 LLM_MODEL
    AGENT_RUN_DB_PATH: str = os.path.join(BASE_DIR, os.getenv("AGENT_RUN_DB_PATH", "./data/agent_runs.db").lstrip("./"))
    AGENT_TIMEOUT_SECONDS: int = int(os.getenv("AGENT_TIMEOUT_SECONDS", "300"))

    # ---- 高德地图：事实核验增量（地理编码 / POI 营业时间 / 驾车距离），含本地缓存与配额护栏 ----
    AMAP_ENABLED: bool = os.getenv("AMAP_ENABLED", "0") == "1"          # 拿到 Web 服务 Key 后置 1
    AMAP_API_KEY: str = os.getenv("AMAP_API_KEY", "")
    AMAP_BASE: str = os.getenv("AMAP_BASE", "https://restapi.amap.com/v3")
    AMAP_CACHE_DIR: str = os.path.join(BASE_DIR, os.getenv("AMAP_CACHE_DIR", "./data/cache/amap").lstrip("./"))
    AMAP_DAILY_CALL_LIMIT: int = int(os.getenv("AMAP_DAILY_CALL_LIMIT", "30"))  # 每日真实调用软上限，防调试死循环
    AMAP_HTTP_TIMEOUT: float = float(os.getenv("AMAP_HTTP_TIMEOUT", "10"))
    AMAP_CACHE_TTL_SECONDS: int = int(os.getenv("AMAP_CACHE_TTL_SECONDS", "2592000"))  # 缓存默认 30 天，地理数据变化慢
    AMAP_CACHE_MAX_ENTRIES: int = int(os.getenv("AMAP_CACHE_MAX_ENTRIES", "500"))       # 文件缓存条目上限，超量淘汰最旧

    # ---- 接口级限流（slowapi）：按用户/IP 分桶，阈值为 slowapi 规则字符串；多副本部署需换 Redis 存储 ----
    RATE_LIMIT_ENABLED: bool = os.getenv("RATE_LIMIT_ENABLED", "1") == "1"
    RATE_LIMIT_CHAT: str = os.getenv("RATE_LIMIT_CHAT", "30/minute")
    RATE_LIMIT_IMPORT: str = os.getenv("RATE_LIMIT_IMPORT", "5/minute")
    RATE_LIMIT_LOGIN: str = os.getenv("RATE_LIMIT_LOGIN", "10/minute")
    RATE_LIMIT_AUTH: str = os.getenv("RATE_LIMIT_AUTH", "10/minute")

    # 权限、令牌和多租户；默认关闭便于本地单用户运行。
    AUTH_ENABLED: bool = os.getenv("AUTH_ENABLED", "0") == "1"
    MULTI_TENANT_ENABLED: bool = os.getenv("MULTI_TENANT_ENABLED", "0") == "1"  # 与 AUTH_ENABLED 联动
    AUTH_DB_PATH: str = os.path.join(BASE_DIR, os.getenv("AUTH_DB_PATH", "./data/auth.db").lstrip("./"))
    KB_REGISTRY_DB_PATH: str = os.path.join(BASE_DIR, os.getenv("KB_REGISTRY_DB_PATH", "./data/kb_registry.db").lstrip("./"))
    DEFAULT_TENANT: str = os.getenv("DEFAULT_TENANT", "default")
    JWT_SECRET: str = os.getenv("JWT_SECRET", "")                      # HS256 密钥，长度需 >=32
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_EXPIRE_HOURS: int = int(os.getenv("JWT_ACCESS_EXPIRE_HOURS", "2"))
    JWT_REFRESH_EXPIRE_DAYS: int = int(os.getenv("JWT_REFRESH_EXPIRE_DAYS", "7"))
    SEED_ADMIN_USERNAME: str = os.getenv("SEED_ADMIN_USERNAME", "")    # 启动播种管理员（可空）
    SEED_ADMIN_PASSWORD: str = os.getenv("SEED_ADMIN_PASSWORD", "")
    COOKIE_SECURE: bool = os.getenv("COOKIE_SECURE", "0") == "1"       # 生产 HTTPS 置 1
    # 浏览器写请求的可信来源必须按 scheme://host:port 完整匹配；生产环境必须显式覆盖为正式域名。
    TRUSTED_ORIGINS: tuple[str, ...] = tuple(
        origin.strip().rstrip("/")
        for origin in os.getenv(
            "TRUSTED_ORIGINS",
            "http://127.0.0.1:5173,http://localhost:5173,"
            "http://127.0.0.1:8200,http://localhost:8200",
        ).split(",")
        if origin.strip()
    )

    # 视频和图片数据需要额外样本或外部服务，因此默认关闭。
    VIDEO_RETRIEVAL_ENABLED: bool = os.getenv("VIDEO_RETRIEVAL_ENABLED", "0") == "1"
    MULTIMODAL_ENABLED: bool = os.getenv("MULTIMODAL_ENABLED", "0") == "1"

    # 可选事实核验收据。
    VERIFY_ENABLED: bool = os.getenv("VERIFY_ENABLED", "0") == "1"


settings = Settings()

if __name__ == "__main__":
    logger.info("配置加载完成：LLM={} EMBED={} DIM={}", settings.LLM_MODEL, settings.EMBED_MODEL, settings.EMBEDDING_DIM)
