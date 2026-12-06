"""HTTP 路由：舞监发令服务全部接口。"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import services
from app.database import SessionLocal, cue_write_lock, get_session
from app.models import Cue, FiringRecord
from app.schemas import (
    CueCreate,
    CueRevise,
    CueState,
    CueSummary,
    FireIn,
    FireResult,
    FiringRecordOut,
    ReadyIn,
    ReadyResult,
    ReviseResult,
    WaitOverview,
)

router = APIRouter(prefix="/api")


def _state(session: Session, cue: Cue) -> CueState:
    return CueState(**services.build_state(session, cue))


@contextmanager
def _locked_session(cue_id: int) -> Iterator[Session]:
    """先取该提示的进程内写锁，再在锁内开启数据库会话。

    顺序不能反：若先开会话，等待锁期间事务已开始、SQLite 读快照被固定，
    拿锁后重读仍是旧数据。锁内开会话保证本事务的第一条语句发生在前一个写
    操作完整提交之后，读到的必为最新已提交状态。
    """
    with cue_write_lock(cue_id):
        session = SessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


@router.post("/cues", response_model=CueState, status_code=201, tags=["提示与稿件"])
def create_cue(body: CueCreate, session: Session = Depends(get_session)) -> CueState:
    """建提示并出初稿。存在循环等待时整体退回（400），不留任何稿件。"""
    cue = services.create_cue(session, body.title, body.positions)
    return _state(session, cue)


@router.get("/cues", response_model=list[CueSummary], tags=["提示与稿件"])
def list_cues(session: Session = Depends(get_session)) -> list[CueSummary]:
    cues = session.scalars(select(Cue).order_by(Cue.id)).all()
    return [
        CueSummary(
            cue_id=c.id,
            title=c.title,
            current_version=c.current_version,
            fired=c.fired,
            all_ready=services.build_state(session, c)["all_ready"],
        )
        for c in cues
    ]


@router.get("/cues/{cue_id}", response_model=CueState, tags=["提示与稿件"])
def get_cue_state(cue_id: int, session: Session = Depends(get_session)) -> CueState:
    """查现行稿下各岗位口令、等待关系与就绪情况。"""
    cue = services.get_cue(session, cue_id)
    return _state(session, cue)


@router.post("/cues/{cue_id}/revise", response_model=ReviseResult, tags=["提示与稿件"])
def revise_cue(cue_id: int, body: CueRevise) -> ReviseResult:
    """未发令可改稿，生成新稿号。

    口令或等待关系被改的岗位、以及新版中直接或间接等它的岗位须重报；
    其余岗位保留就绪。循环等待退回，不产生新版。
    与同提示的就绪回报串行：后入账者在前者提交后才开事务，避免交错丢失更新。
    """
    with _locked_session(cue_id) as session:
        cue = services.get_cue(session, cue_id)
        result = services.revise_cue(session, cue, body.positions, body.note)
        return ReviseResult(**result)


@router.post("/cues/{cue_id}/ready", response_model=ReadyResult, tags=["就绪回报"])
def report_ready(cue_id: int, body: ReadyIn) -> ReadyResult:
    """岗位凭稿号报就绪；前置齐备才受理，旧稿号一律拒收。

    与同提示的改稿串行：回报先入账则改稿按结转规则处理，改稿先入账则本回报
    按现行稿号规则拒收，已登记的就绪状态不受影响。
    """
    with _locked_session(cue_id) as session:
        cue = services.get_cue(session, cue_id)
        services.report_ready(session, cue, body.position.strip(), body.version)
        return ReadyResult(
            cue_id=cue.id,
            position=body.position.strip(),
            version=cue.current_version,
            state=_state(session, cue),
        )


@router.get("/cues/{cue_id}/waiting", response_model=WaitOverview, tags=["就绪回报"])
def waiting_overview(cue_id: int, session: Session = Depends(get_session)) -> WaitOverview:
    """舞监查各岗位在等谁（直接前置 + 传递依赖中尚未就绪者）。"""
    cue = services.get_cue(session, cue_id)
    return WaitOverview(**services.wait_overview(session, cue))


@router.post("/cues/{cue_id}/fire", response_model=FireResult, tags=["发令留档"])
def fire_cue(cue_id: int, body: FireIn) -> FireResult:
    """凭稿号发令：稿号须为现行稿且全员就绪；每条提示只发一次并留档。

    与同提示的改稿/回报共用同一把写锁，发令判定基于已提交的最新就绪状态。
    """
    with _locked_session(cue_id) as session:
        cue = services.get_cue(session, cue_id)
        record = services.fire_cue(session, cue, body.version)
        return FireResult(
            cue_id=cue.id,
            version=record.version,
            fired_at=record.fired_at,
            snapshot=record.snapshot,
        )


@router.get(
    "/cues/{cue_id}/firing", response_model=FiringRecordOut | None, tags=["发令留档"]
)
def get_firing(cue_id: int, session: Session = Depends(get_session)):
    """取当次口令留档；未发令返回 null。"""
    cue = services.get_cue(session, cue_id)
    record = session.scalar(
        select(FiringRecord).where(FiringRecord.cue_id == cue.id)
    )
    if record is None:
        return None
    return FiringRecordOut(
        cue_id=cue.id,
        version=record.version,
        fired_at=record.fired_at,
        snapshot=record.snapshot,
    )
