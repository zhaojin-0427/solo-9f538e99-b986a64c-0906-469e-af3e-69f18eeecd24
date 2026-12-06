"""ORM 模型：提示、稿件、岗位稿、就绪回报与发令留档。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Cue(Base):
    """一条舞台提示（cue）。其下各版稿件按 version 递增。"""

    __tablename__ = "cues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    fired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    drafts: Mapped[list["Draft"]] = relationship(
        back_populates="cue", cascade="all, delete-orphan"
    )
    firing: Mapped["FiringRecord | None"] = relationship(
        back_populates="cue", cascade="all, delete-orphan", uselist=False
    )


class Draft(Base):
    """提示的某一版稿件。岗位稿以 JSON 整体存于 positions。"""

    __tablename__ = "drafts"
    __table_args__ = (UniqueConstraint("cue_id", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cue_id: Mapped[int] = mapped_column(ForeignKey("cues.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # [{"position": "音响", "command": "音乐起", "requires": ["灯光"]}, ...]
    positions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    cue: Mapped[Cue] = relationship(back_populates="drafts")


class ReadyReport(Base):
    """岗位就绪状态。

    每个岗位在一条提示下至多一行：报就绪时登记其依据的稿件版本号。
    换版时由领域逻辑维护 ready_version；旧稿回报不会提升版本号。
    """

    __tablename__ = "ready_reports"
    __table_args__ = (UniqueConstraint("cue_id", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cue_id: Mapped[int] = mapped_column(ForeignKey("cues.id"), nullable=False)
    position: Mapped[str] = mapped_column(String(100), nullable=False)
    ready_version: Mapped[int] = mapped_column(Integer, nullable=False)
    reported_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class FiringRecord(Base):
    """发令留档：每条提示至多一条，快照当次口令与等待关系。"""

    __tablename__ = "firing_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cue_id: Mapped[int] = mapped_column(
        ForeignKey("cues.id"), unique=True, nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # 与当时稿件一致的岗位口令快照
    snapshot: Mapped[list] = mapped_column(JSON, nullable=False)
    fired_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    cue: Mapped[Cue] = relationship(back_populates="firing")
