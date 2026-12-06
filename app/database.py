"""SQLite 引擎与会话管理。

数据库文件路径由环境变量 CUE_DB_PATH 控制，默认 /data/stage.db
（容器内挂载点）。测试时可指向临时文件或内存库。
"""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DB_PATH = os.environ.get("CUE_DB_PATH", "/data/stage.db")


def _build_engine():
    if DB_PATH.startswith("sqlite"):
        url = DB_PATH  # 允许 sqlite:///:memory: 形式
        parent = None
    else:
        url = f"sqlite:///{DB_PATH}"
        parent = Path(DB_PATH).parent
    if parent is not None:
        parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False},
        future=True,
    )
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
