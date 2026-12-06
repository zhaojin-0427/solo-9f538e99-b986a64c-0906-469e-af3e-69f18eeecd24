"""请求 / 响应 Pydantic 模型（/docs 中据此展示中文接口说明）。"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class PositionIn(BaseModel):
    """单岗位口令及其必须先就绪的前置岗位。"""

    position: str = Field(..., min_length=1, max_length=100, description="岗位名，如 音响/灯光/幕工")
    command: str = Field(..., min_length=1, max_length=300, description="该岗位在本提示下的口令原文")
    requires: list[str] = Field(
        default_factory=list, description="须先就绪的岗位名列表（直接前置）"
    )

    @field_validator("position", "command")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("不能为空字符串")
        return v

    @field_validator("requires")
    @classmethod
    def _strip_requires(cls, v: list[str]) -> list[str]:
        return [r.strip() for r in v]


class CueCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200, description="提示名称，如 开场提示")
    positions: list[PositionIn] = Field(..., min_length=1, description="各岗位口令与等待关系")


class CueRevise(BaseModel):
    positions: list[PositionIn] = Field(..., min_length=1, description="新版完整稿件（原稿照用的岗位原样回填）")
    note: str | None = Field(None, max_length=500, description="改版备注，可选")


class ReadyIn(BaseModel):
    position: str = Field(..., min_length=1, max_length=100, description="报就绪的岗位名")
    version: int = Field(..., ge=1, description="岗位据以报就绪的稿号（稿件版本号）")


class FireIn(BaseModel):
    version: int = Field(..., ge=1, description="舞监据以发令的稿号")


class PositionState(BaseModel):
    position: str
    command: str
    requires: list[str]
    ready: bool = Field(..., description="是否已按现行稿报就绪")
    ready_version: int | None = Field(None, description="已报就绪所依据的稿号")
    missing_requires: list[str] = Field(
        default_factory=list, description="尚未按现行稿就绪的前置岗位"
    )
    accepted: bool | None = Field(
        None, description="报就绪是否会被受理：前置齐备且稿号现行时为 true"
    )


class CueState(BaseModel):
    cue_id: int
    title: str
    current_version: int
    fired: bool
    all_ready: bool
    positions: list[PositionState]


class ReviseResult(BaseModel):
    cue_id: int
    version: int = Field(..., description="新稿号")
    invalidated: list[str] = Field(..., description="须重报就绪的岗位（含被改岗位及传递依赖）")
    carried: list[str] = Field(..., description="保留现行稿就绪状态的岗位")
    removed: list[str] = Field(..., description="新版中已删除的岗位")


class ReadyResult(BaseModel):
    cue_id: int
    position: str
    version: int = Field(..., description="受理后登记的稿号")
    state: CueState


class FireResult(BaseModel):
    cue_id: int
    version: int
    fired_at: datetime
    snapshot: list[PositionIn] = Field(..., description="当次口令留档快照")


class WaitRow(BaseModel):
    position: str
    waiting_for: list[str] = Field(..., description="直接前置中尚未按现行稿就绪者")
    transitive_unready: list[str] = Field(
        ..., description="传递依赖上尚未就绪的全部岗位（去重、不含直接项）"
    )
    ready: bool


class WaitOverview(BaseModel):
    cue_id: int
    current_version: int
    rows: list[WaitRow]


class FiringRecordOut(BaseModel):
    cue_id: int
    version: int
    fired_at: datetime
    snapshot: list[PositionIn]


class CueSummary(BaseModel):
    cue_id: int
    title: str
    current_version: int
    fired: bool
    all_ready: bool
