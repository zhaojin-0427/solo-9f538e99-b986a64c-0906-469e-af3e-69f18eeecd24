"""SQLite 引擎与会话管理。

数据库文件路径由环境变量 CUE_DB_PATH 控制，默认 /data/stage.db
（容器内挂载点）。测试时可指向临时文件或内存库。

并发正确性（修复“改稿与就绪回报交错把灯光误记未就绪”）由两层保证：

1. 进程内按提示（cue）维度的写锁 ``cue_write_lock``：改稿、就绪回报、发令
   等写操作在**开启数据库会话之前**先取该锁，且会话在锁内开启、提交并关闭。
   于是同一条提示的写操作严格串行，后入账者的第一条 SQL 必然晚于先入账者的
   提交，读到的一定是最新已提交状态，不会拿旧快照结转/拒收而丢失就绪状态。
   部署形态为单 uvicorn worker（见 Dockerfile），进程内锁即可覆盖全部请求线程。

2. 选用 SQLite 默认的回滚日志（rollback journal / delete 模式）而不是 WAL。
   WAL 的读快照绑定在连接上，读写快速交错时复用连接可能停留在旧快照，出现
   “刚提交的建稿/回报在下一个连接看不到”的问题；回滚日志模式没有跨连接的
   快照固定，配合上面的 cue 写锁，单 worker 下并发安全且行为直观。
   仍设置 busy_timeout，使偶发的库级锁等待自动重试而不是立刻报错。

若确需 WAL（例如未来引入多读并发），可用环境变量 CUE_JOURNAL_MODE=wal 打开，
但那时必须同时把部署限定在不会复用连接快照的形态（见 README 待补项）。
"""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DB_PATH = os.environ.get("CUE_DB_PATH", "/data/stage.db")
# 默认回滚日志（delete）；仅允许 SQLite 支持的日志模式，非法值回退到 delete。
_JOURNAL_CHOICES = {"delete", "truncate", "persist", "memory", "wal", "off"}
JOURNAL_MODE = os.environ.get("CUE_JOURNAL_MODE", "delete").lower()
if JOURNAL_MODE not in _JOURNAL_CHOICES:
    JOURNAL_MODE = "delete"

# 每条提示一把可重入写锁；字典本身由 _locks_guard 保护。
_locks_guard = threading.Lock()
_cue_write_locks: dict[int, threading.RLock] = {}


@contextmanager
def cue_write_lock(cue_id: int):
    """串行化同一条提示上的写操作（改稿/回报/发令）。

    RLock 可重入，便于同一线程内嵌套调用；锁在数据库会话开启前获取、
    会话提交/回滚并关闭后释放，保证后一个写操作看到前一个的完整结果。
    """
    with _locks_guard:
        lock = _cue_write_locks.get(cue_id)
        if lock is None:
            lock = threading.RLock()
            _cue_write_locks[cue_id] = lock
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def _build_engine() -> Engine:
    if DB_PATH.startswith("sqlite"):
        url = DB_PATH  # 允许 sqlite:///:memory: 形式
        parent = None
    else:
        url = f"sqlite:///{DB_PATH}"
        parent = Path(DB_PATH).parent
    if parent is not None:
        parent.mkdir(parents=True, exist_ok=True)
    is_memory = url in ("sqlite://", "sqlite:///:memory:")
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 10},
        # 会话归还连接池时一律 rollback，杜绝只读会话遗留事务把旧状态带给下个请求。
        pool_reset_on_return="rollback",
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        # 内存库不支持持久化日志模式设置；文件库按配置选日志模式（默认 delete）。
        if not is_memory:
            cursor.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
        # 偶发库级锁等待时自动重试 10s，而不是立刻抛 database is locked。
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()

    return engine


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_session():
    """FastAPI 依赖：每请求一个会话。"""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    # 延迟导入，避免模型与引擎初始化形成循环
    from app import models  # noqa: F401

    Base.metadata.create_all(engine)
