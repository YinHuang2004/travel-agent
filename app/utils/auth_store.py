# -*- coding: utf-8 -*-
"""用户与租户存储（SQLite 独立 auth.db）：用户表 + refresh token 表。

- users：id / username(唯一) / password_hash(bcrypt加盐) / role(admin|user) / tenant_id / created_at；
- refresh_tokens：落库可吊销的 refresh token（token_hash / user_id / expires_at / revoked）；
- AUTH_ENABLED=False 时鉴权依赖会直接使用匿名用户，本模块不参与请求路径。

纪律：密码只存 bcrypt 哈希；refresh token 只存 sha256 指纹（泄露库不等于泄露令牌）。
"""
import hashlib
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from typing import Dict, Optional

from app.conf.settings import settings
from app.core.logger import logger
from app.utils.tenant_utils import validate_tenant_id

_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None


def _get_conn() -> sqlite3.Connection:
    """延迟初始化认证数据库；调用方必须在模块锁内使用共享连接。"""
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(settings.AUTH_DB_PATH, check_same_thread=False)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                tenant_id TEXT NOT NULL DEFAULT 'default',
                created_at TEXT NOT NULL
            )
        """)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS refresh_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_hash TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
        _conn.commit()
    return _conn


def hash_password(plain: str) -> str:
    """bcrypt 加盐哈希（直接使用 bcrypt 库；passlib 1.7.4 与 bcrypt>=4.1 不兼容已弃用）。"""
    import bcrypt
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验 bcrypt 哈希；损坏或非预期格式按认证失败处理，不泄露解析细节。"""
    import bcrypt
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:  # noqa: BLE001 —— 哈希格式异常一律视为校验失败
        return False


def create_user(username: str, password: str, role: str = "user", tenant_id: str = "") -> Dict:
    """创建用户（username 唯一冲突抛 ValueError）。"""
    tenant = validate_tenant_id(
        tenant_id or (settings.DEFAULT_TENANT if not settings.MULTI_TENANT_ENABLED else _tenant_from(username))
    )
    now = datetime.now().isoformat(timespec="seconds")
    with _lock:
        conn = _get_conn()
        exists = conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone()
        if exists:
            raise ValueError(f"用户名已存在：{username}")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, tenant_id, created_at) VALUES (?,?,?,?,?)",
            (username, hash_password(password), role, tenant, now),
        )
        conn.commit()
    logger.info("创建用户：{} role={} tenant={}", username, role, tenant)
    return {"username": username, "role": role, "tenant_id": tenant}


def _tenant_from(username: str) -> str:
    """多租户模式下按用户名后缀推断租户（如 alice@a → 租户 a）；无后缀归 default。"""
    return username.split("@", 1)[1] if "@" in username else settings.DEFAULT_TENANT


def get_user(username: str) -> Optional[Dict]:
    """按唯一用户名读取认证记录，未命中返回 ``None``。"""
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT id, username, password_hash, role, tenant_id FROM users WHERE username=?", (username,)
        ).fetchone()
    if not row:
        return None
    return {"id": row[0], "username": row[1], "password_hash": row[2], "role": row[3], "tenant_id": row[4]}


def get_user_by_id(user_id: int) -> Optional[Dict]:
    """按主键读取用户，供 refresh token 换取新访问令牌。"""
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT id, username, password_hash, role, tenant_id FROM users WHERE id=?", (user_id,)
        ).fetchone()
    if not row:
        return None
    return {"id": row[0], "username": row[1], "password_hash": row[2], "role": row[3], "tenant_id": row[4]}


def authenticate(username: str, password: str) -> Optional[Dict]:
    """用户名密码校验；成功返回用户 dict，失败返回 None。"""
    user = get_user(username)
    if user and verify_password(password, user["password_hash"]):
        return user
    return None


def _token_fingerprint(token: str) -> str:
    """计算不可逆令牌指纹，避免数据库泄露时暴露可直接使用的 refresh token。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def save_refresh_token(token: str, user_id: int, expires_at: datetime) -> None:
    """保存 refresh token 指纹及有效期；同一令牌重复写入时重置为有效。"""
    with _lock:
        conn = _get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO refresh_tokens (token_hash, user_id, expires_at, revoked, created_at) VALUES (?,?,?,0,?)",
            (_token_fingerprint(token), user_id, expires_at.isoformat(timespec="seconds"),
             datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()


def get_refresh_token(token: str) -> Optional[Dict]:
    """返回 {user_id, expires_at, revoked}；不存在/已吊销/过期返回 None。"""
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT user_id, expires_at, revoked FROM refresh_tokens WHERE token_hash=?",
            (_token_fingerprint(token),),
        ).fetchone()
    if not row:
        return None
    user_id, expires_at, revoked = row
    if revoked or datetime.fromisoformat(expires_at) < datetime.now():
        return None
    return {"user_id": user_id, "expires_at": expires_at}


def revoke_refresh_token(token: str) -> None:
    """软吊销 refresh token，使后续刷新失败同时保留审计记录。"""
    with _lock:
        conn = _get_conn()
        conn.execute("UPDATE refresh_tokens SET revoked=1 WHERE token_hash=?", (_token_fingerprint(token),))
        conn.commit()


def seed_admin() -> None:
    """启动时播种管理员（.env 配 SEED_ADMIN_USERNAME/PASSWORD 才生效；已存在则跳过）。"""
    if not settings.AUTH_ENABLED or not settings.SEED_ADMIN_USERNAME or not settings.SEED_ADMIN_PASSWORD:
        return
    if get_user(settings.SEED_ADMIN_USERNAME):
        return
    create_user(settings.SEED_ADMIN_USERNAME, settings.SEED_ADMIN_PASSWORD, role="admin",
                tenant_id=settings.DEFAULT_TENANT)
    logger.info("已播种管理员：{}", settings.SEED_ADMIN_USERNAME)
